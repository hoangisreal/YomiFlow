from datetime import UTC, datetime
from typing import Any

import httpx
import openai
import pytest
from google.genai import errors as genai_errors
from google.genai import types as gtypes
from openai.types.chat import ChatCompletion

from yomiflow.llm.base import read_api_key
from yomiflow.llm.deepseek import DeepSeekProvider
from yomiflow.llm.errors import (
    BudgetExceededError,
    MissingAPIKeyError,
    ProviderError,
    RateLimitError,
    RefusalError,
    TransientError,
)
from yomiflow.llm.gemini import GeminiProvider
from yomiflow.llm.mock import MockProvider
from yomiflow.llm.pricing import Budget, cost_usd, is_deepseek_offpeak, price_for
from yomiflow.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.llm.types import LLMRequest, LLMResult, Message, Usage

REQ = LLMRequest(model="deepseek-flash", messages=(Message(role="user", content="Hello"),))


def test_missing_key_names_var_not_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(MissingAPIKeyError, match="DEEPSEEK_API_KEY"):
        read_api_key("DEEPSEEK_API_KEY")


def test_mock_records_and_raises() -> None:
    mock = MockProvider(["Xin chào", RateLimitError("slow down", retry_after=2.0)])
    assert mock.complete(REQ).text == "Xin chào"
    with pytest.raises(RateLimitError):
        mock.complete(REQ)
    assert len(mock.calls) == 2


# ------------------------------------------------------------------ DeepSeek with a fake client
class _FakeCompletions:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _FakeOpenAI:
    def __init__(self, outcome: Any) -> None:
        self.completions = _FakeCompletions(outcome)
        self.chat = self


def _completion(finish: str = "stop") -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {"role": "assistant", "content": "Chào"},
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 5,
                "total_tokens": 105,
                "prompt_cache_hit_tokens": 80,
                "prompt_cache_miss_tokens": 20,
            },
        }
    )


def _status_error(cls: type[openai.APIStatusError], code: int, headers: dict[str, str]) -> Any:
    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    response: Any = httpx.Response(code, headers=headers, request=req)
    return cls("err", response=response, body=None)


def test_deepseek_maps_usage_and_disables_thinking() -> None:
    fake = _FakeOpenAI(_completion())
    result = DeepSeekProvider(client=fake).complete(REQ)
    assert result.text == "Chào"
    assert (result.usage.cache_hit_tokens, result.usage.cache_miss_tokens) == (80, 20)
    assert fake.completions.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "reasoning_effort" not in fake.completions.kwargs


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (_status_error(openai.RateLimitError, 429, {"retry-after": "3"}), RateLimitError),
        (_status_error(openai.InternalServerError, 500, {}), TransientError),
        (_status_error(openai.AuthenticationError, 401, {}), ProviderError),
        (_completion("content_filter"), RefusalError),
    ],
)
def test_deepseek_error_mapping(outcome: Any, expected: type[Exception]) -> None:
    with pytest.raises(expected) as exc:
        DeepSeekProvider(client=_FakeOpenAI(outcome)).complete(REQ)
    if isinstance(exc.value, RateLimitError):
        assert exc.value.retry_after == 3.0


# ------------------------------------------------------------------ Gemini with a fake client
class _FakeModels:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    def generate_content(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class _FakeGenai:
    def __init__(self, outcome: Any) -> None:
        self.models = _FakeModels(outcome)


def _gresp(finish: str = "STOP") -> gtypes.GenerateContentResponse:
    return gtypes.GenerateContentResponse(
        candidates=[
            gtypes.Candidate(
                content=gtypes.Content(
                    role="model",
                    parts=[gtypes.Part(text="nghĩ...", thought=True), gtypes.Part(text="Chào")],
                ),
                finish_reason=gtypes.FinishReason(finish),
            )
        ],
        usage_metadata=gtypes.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            cached_content_token_count=60,
            candidates_token_count=4,
            thoughts_token_count=7,
        ),
    )


def test_gemini_maps_roles_usage_and_drops_thoughts() -> None:
    fake = _FakeGenai(_gresp())
    req = LLMRequest(
        model="gemini-3.8-flash",
        messages=(
            Message(role="system", content="sys"),
            Message(role="user", content="u"),
            Message(role="assistant", content="a"),
        ),
    )
    result = GeminiProvider(client=fake).complete(req)
    assert result.text == "Chào"
    assert (result.usage.cache_hit_tokens, result.usage.cache_miss_tokens) == (60, 40)
    assert result.usage.reasoning_tokens == 7
    assert [c.role for c in fake.models.kwargs["contents"]] == ["user", "model"]
    assert fake.models.kwargs["config"].system_instruction == "sys"


def test_gemini_refusal_and_errors() -> None:
    with pytest.raises(RefusalError):
        GeminiProvider(client=_FakeGenai(_gresp("SAFETY"))).complete(REQ)
    with pytest.raises(RateLimitError):
        GeminiProvider(client=_FakeGenai(genai_errors.ClientError(429, {}))).complete(REQ)
    with pytest.raises(TransientError):
        GeminiProvider(client=_FakeGenai(genai_errors.ServerError(503, {}))).complete(REQ)


def test_gemini_tells_a_connection_that_never_opened_from_a_slow_answer() -> None:
    import httpx2

    from yomiflow.llm.errors import ConnectionLostError

    with pytest.raises(ConnectionLostError) as lost:
        GeminiProvider(client=_FakeGenai(httpx2.ConnectTimeout("x"))).complete(REQ)
    assert str(lost.value).startswith("không kết nối được tới gemini")
    with pytest.raises(ConnectionLostError):
        GeminiProvider(client=_FakeGenai(httpx2.ConnectError("x"))).complete(REQ)
    with pytest.raises(ConnectionLostError):
        GeminiProvider(client=_FakeGenai(httpx2.ProxyError("x"))).complete(REQ)
    with pytest.raises(TransientError) as cut:
        GeminiProvider(client=_FakeGenai(httpx2.ReadError("x"))).complete(REQ)
    assert not isinstance(cut.value, ConnectionLostError)
    with pytest.raises(TransientError) as slow:
        GeminiProvider(client=_FakeGenai(httpx2.ReadTimeout("x"))).complete(REQ)
    assert not isinstance(slow.value, ConnectionLostError)
    assert str(slow.value) == "gemini: trả lời quá chậm"  # no class name


# ------------------------------------------------------------------ retry, pricing, budget
def test_runner_retries_transient_then_records() -> None:
    sleeps: list[float] = []
    records: list[tuple[str, str | None]] = []
    mock = MockProvider([RateLimitError("x", retry_after=1.5), TransientError("y"), "ok"])
    runner = LLMRunner(
        mock,
        retry=RetryPolicy(sleep=sleeps.append),
        recorder=lambda purpose, prov, model, res, cost, err: records.append((purpose, err)),
    )
    assert runner.complete(REQ, purpose="translate").text == "ok"
    assert sleeps[0] == 1.5 and len(sleeps) == 2
    assert records == [("translate", None)]


def test_runner_does_not_sleep_after_its_last_attempt() -> None:
    sleeps: list[float] = []
    mock = MockProvider([TransientError("a"), TransientError("b"), TransientError("c")])
    runner = LLMRunner(mock, retry=RetryPolicy(attempts=3, sleep=sleeps.append))
    with pytest.raises(TransientError, match="c"):
        runner.complete(REQ, purpose="t")
    assert len(mock.calls) == 3 and len(sleeps) == 2  # no wait before giving up


def test_runner_does_not_retry_refusal() -> None:
    mock = MockProvider([RefusalError("no")])
    with pytest.raises(RefusalError):
        LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None)).complete(REQ, purpose="t")
    assert len(mock.calls) == 1


def test_offpeak_pricing_and_budget() -> None:
    peak = datetime(2026, 12, 7, 2, tzinfo=UTC)  # Monday 02:00 UTC
    off = datetime(2026, 12, 7, 12, tzinfo=UTC)
    assert not is_deepseek_offpeak(peak) and is_deepseek_offpeak(off)
    assert is_deepseek_offpeak(datetime(2026, 12, 6, 2, tzinfo=UTC))  # Sunday
    p_peak, p_off = price_for("deepseek-flash", peak), price_for("deepseek-flash", off)
    assert p_peak is not None and p_off is not None and p_off.output == p_peak.output / 2
    g26 = price_for("gemini-3.8-flash", datetime(2026, 12, 31, tzinfo=UTC))
    g27 = price_for("gemini-3.8-flash", datetime(2027, 1, 2, tzinfo=UTC))
    assert g26 is not None and g27 is not None and g27.input_miss == 2 * g26.input_miss
    usage = Usage(input_tokens=1_000_000, cache_hit_tokens=0, cache_miss_tokens=1_000_000)
    assert cost_usd("deepseek-flash", usage, peak) == pytest.approx(0.30)
    budget = Budget(0.01)
    budget.charge(0.009)
    with pytest.raises(BudgetExceededError):
        budget.check(0.002)
    runner = LLMRunner(MockProvider(["x"]), budget=Budget(0.0))
    with pytest.raises(BudgetExceededError):
        runner.complete(REQ, purpose="t")


def test_result_model_is_frozen() -> None:
    r = LLMResult(provider="p", model="m", text="t", usage=Usage())
    with pytest.raises(ValueError):
        r.text = "x"


def test_budget_reservation_blocks_parallel_overspend() -> None:
    budget = Budget(1.0)
    first = budget.reserve(0.6)
    with pytest.raises(BudgetExceededError):
        budget.reserve(0.6)  # the first call has not been charged yet, but it is reserved
    budget.settle(first, 0.1)
    assert budget.spent_usd == pytest.approx(0.1)
    budget.settle(budget.reserve(0.6), 0.6)
    assert budget.spent_usd == pytest.approx(0.7)


def test_gemini_bills_thoughts_as_output() -> None:
    # Thoughts are billed as output, but candidates_token_count excludes them.
    result = GeminiProvider(client=_FakeGenai(_gresp())).complete(REQ)
    assert (result.usage.output_tokens, result.usage.reasoning_tokens) == (4 + 7, 7)
    price = price_for("gemini-3.8-flash", datetime(2026, 12, 6, tzinfo=UTC))
    assert price is not None
    by_hand = (40 * price.input_miss + 60 * price.input_hit + 11 * price.output) / 1_000_000
    got = cost_usd("gemini-3.8-flash", result.usage, datetime(2026, 12, 6, tzinfo=UTC))
    assert got == pytest.approx(by_hand)


@pytest.mark.parametrize("module", ["httpx", "httpx2"])
def test_gemini_network_errors_are_transient(module: str) -> None:
    # Connection failures and timeouts from the HTTP layer must be retried, not crash a job.
    http = pytest.importorskip(module)
    for exc in (http.ConnectError("down"), http.ReadTimeout("slow")):
        with pytest.raises(TransientError):
            GeminiProvider(client=_FakeGenai(exc)).complete(REQ)


def test_gemini_client_has_a_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    from google import genai as google_genai

    import yomiflow.llm.gemini as gem

    made: dict[str, Any] = {}
    monkeypatch.setattr(gem, "resolve_key", lambda *_a, **_k: "test-key")
    monkeypatch.setattr(google_genai, "Client", lambda **kw: made.update(kw) or object())
    GeminiProvider()
    assert made["http_options"].timeout == gem.TIMEOUT_MS


@pytest.mark.parametrize(
    ("cls", "code", "kind", "hint"),
    [
        # AccountError subclasses FatalProviderError: a listed route may switch model on it.
        (openai.AuthenticationError, 401, "AccountError", "key"),
        (openai.APIStatusError, 402, "AccountError", "hết tiền"),
        (openai.PermissionDeniedError, 403, "AccountError", "quyền"),
        (openai.NotFoundError, 404, "FatalProviderError", "model"),
        (openai.BadRequestError, 400, "RequestRejectedError", "không hợp lệ"),
        (openai.UnprocessableEntityError, 422, "RequestRejectedError", "tham số"),
    ],
)
def test_http_errors_say_what_went_wrong_without_the_body(
    cls: type[openai.APIStatusError], code: int, kind: str, hint: str
) -> None:
    # "deepseek HTTP 402" alone did not tell the user they ran out of credit.
    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    secret_body = {"error": {"message": "key sk-****abcd invalid"}}
    response: Any = httpx.Response(code, request=req, json=secret_body)
    err = cls("x", response=response, body=secret_body)
    with pytest.raises(ProviderError) as exc:
        DeepSeekProvider(client=_FakeOpenAI(err)).complete(REQ)
    assert type(exc.value).__name__ == kind and exc.value.status == code
    assert hint in str(exc.value) and "abcd" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_gemini_client_errors_are_classified_like_openai() -> None:
    from yomiflow.llm.errors import FatalProviderError, RequestRejectedError

    with pytest.raises(FatalProviderError):
        GeminiProvider(client=_FakeGenai(genai_errors.ClientError(403, {}))).complete(REQ)
    with pytest.raises(RequestRejectedError) as exc:
        GeminiProvider(client=_FakeGenai(genai_errors.ClientError(400, {}))).complete(REQ)
    assert exc.value.status == 400
