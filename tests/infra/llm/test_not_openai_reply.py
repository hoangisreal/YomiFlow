"""A 200 reply that is not a chat completion: a web page behind a wrong Base URL, or cut JSON."""

import json
from collections.abc import Callable
from pathlib import Path

import httpx2  # the transport the openai SDK uses
import pytest
from fastapi.testclient import TestClient

from yomiflow.infra.llm import openai_compat
from yomiflow.infra.llm.errors import (
    AccountError,
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    ProviderError,
    RequestRejectedError,
    TransientError,
)
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider, make_client
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.profiles import PRESETS, ModelPrice, ProviderProfile
from yomiflow.infra.llm.runtime import CallRecord, LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases.config import Settings

PROFILE = ProviderProfile(name="gw", base_url="https://gw.example")
REQ = LLMRequest(model="m", messages=(Message(role="user", content="Hello"),))
GOOD = json.dumps(
    {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "xin chào"},
            }
        ],
    },
    ensure_ascii=False,
).encode()
PAGE = b"<!doctype html><html><body>Sign in</body></html>"
# Cut inside a string, and inside the two bytes of the "à" of "chào".
CUT = [GOOD[:60], GOOD[: GOOD.index("à".encode()) + 1], b""]


def _provider(*replies: tuple[bytes, str]) -> tuple[OpenAICompatProvider, list[int]]:
    """Answers with each (body, content type) in turn, then the last one again."""
    calls: list[int] = []

    def handler(_request: httpx2.Request) -> httpx2.Response:
        body, kind = replies[min(len(calls), len(replies) - 1)]
        calls.append(1)
        return httpx2.Response(200, content=body, headers={"content-type": kind})

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return OpenAICompatProvider(PROFILE, client=make_client(PROFILE, "k", http_client=http)), calls


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (PAGE, "text/html"),
        (PAGE, "application/json"),  # a proxy that mislabels its page
        (b"[]", "application/json"),
        (b"null", "application/json"),
        (b'{"choices": [{"text": "old completions API"}]}', "application/json"),
        (b'{"choices": "none"}', "application/json"),
    ],
)
def test_a_reply_that_is_not_a_completion_names_the_base_url(body: bytes, kind: str) -> None:
    provider, calls = _provider((body, kind))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    with pytest.raises(FatalProviderError, match=r"gw.*Base URL.*/v1") as err:
        runner.complete(REQ, purpose="t")
    assert code_of(err.value) == ("llm_not_openai", {"conn": "gw"})
    assert "Sign in" not in str(err.value)
    assert len(calls) == 1  # the address will not answer better the next time


@pytest.mark.parametrize("body", CUT)
def test_cut_json_is_retried(body: bytes) -> None:
    provider, calls = _provider((body, "application/json"), (GOOD, "application/json"))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(REQ, purpose="t").text == "xin chào"
    assert len(calls) == 2


def test_json_cut_every_time_ends_as_a_transient_error_without_the_reply() -> None:
    provider, _calls = _provider((CUT[1], "application/json"))
    with pytest.raises(TransientError, match="gw") as err:
        provider.complete(REQ)
    # The decode error holds the whole reply (book text): it must not be chained into a log.
    assert err.value.__cause__ is None and err.value.__suppress_context__


@pytest.mark.parametrize(("body", "kind"), [(PAGE, "text/html"), (CUT[0], "application/json")])
def test_the_probe_route_answers_in_its_normal_shape(
    body: bytes, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(
        profile: ProviderProfile, key: str, *, _make: Callable[..., object] = make_client
    ) -> object:
        reply = httpx2.Response(200, content=body, headers={"content-type": kind})
        http = httpx2.Client(transport=httpx2.MockTransport(lambda _r: reply))
        return _make(profile, key, http_client=http)

    monkeypatch.setattr(openai_compat, "make_client", fake)
    monkeypatch.setattr(RetryPolicy, "delay", lambda *_a: 0.0)
    gw = PROFILE.model_copy(update={"requires_key": False})
    settings = Settings(data_dir=tmp_path / "d", providers={**PRESETS, "gw": gw})
    app = create_app(settings.all_on("gw", "m"))
    with TestClient(base_url="http://localhost", app=app, raise_server_exceptions=False) as client:
        reply = client.post("/api/v1/probe", json={})
    assert reply.status_code == 200
    view = reply.json()
    assert (view["ok"], view["model"]) == (False, "gw:m")
    assert view["problem"].startswith("gw: ") and "Error" not in view["problem"]


def test_a_completion_is_still_read() -> None:
    provider, _calls = _provider((GOOD, "application/json"))
    result: LLMResult = provider.complete(REQ)
    assert result.text == "xin chào"
    empty, _calls = _provider((b'{"choices": []}', "application/json"))
    with pytest.raises(ProviderError, match="choices"):  # a gateway's upstream trouble
        empty.complete(REQ)


@pytest.mark.parametrize("kind", ["text/plain", "text/html"])
def test_an_empty_reply_is_retried_whatever_its_type(kind: str) -> None:
    provider, calls = _provider((b"", kind), (GOOD, "application/json"))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(REQ, purpose="t").text == "xin chào"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "choice",
    [{"finish_reason": "error", "message": None}, {"error": {"code": 400}, "message": None}],
)
def test_an_upstream_error_inside_choices_does_not_stop_the_run(choice: dict[str, object]) -> None:
    provider, _calls = _provider((json.dumps({"choices": [choice]}).encode(), "application/json"))
    with pytest.raises(ProviderError) as err:
        provider.complete(REQ)
    assert not isinstance(err.value, FatalProviderError)


@pytest.mark.parametrize("status", [500, 502, 503, 504, 520])
def test_a_proxy_error_page_stays_transient(status: int) -> None:
    page = httpx2.Response(status, content=PAGE, headers={"content-type": "text/html"})
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _r: page))
    provider = OpenAICompatProvider(PROFILE, client=make_client(PROFILE, "k", http_client=http))
    with pytest.raises(TransientError):
        provider.complete(REQ)


def _reply(usage: object = None, **choice: object) -> bytes:
    message = {"role": "assistant", "content": "xin chào"}
    fields = {"index": 0, "finish_reason": "stop", "message": message, **choice}
    return json.dumps({"model": "m", "choices": [fields], "usage": usage}).encode()


# Mistral's shape for a model that reasons (docs.mistral.ai, "Handling thinking chunks").
CHUNKS = [
    {"type": "thinking", "thinking": [{"type": "text", "text": "suy nghĩ"}]},
    {"type": "text", "text": "xin "},
    {"type": "text", "text": "chào"},
]


@pytest.mark.parametrize(
    ("content", "usage", "tokens"),
    [
        (CHUNKS, {"prompt_tokens": 1000, "completion_tokens": 2000}, (1000, 2000)),
        ("xin chào", {}, (0, 0)),
        ("xin chào", {"prompt_tokens": 1000, "completion_tokens": None}, (1000, 0)),
        ("xin chào", {"prompt_tokens": "many", "completion_tokens": 2000}, (0, 2000)),
        ("xin chào", {"prompt_tokens": 10**400, "completion_tokens": 2000}, (0, 2000)),
    ],
)
def test_a_paid_reply_of_another_shape_is_read_and_charged(
    content: object, usage: object, tokens: tuple[int, int]
) -> None:
    body = _reply(usage, message={"role": "assistant", "content": content})
    provider, calls = _provider((body, "application/json"))
    priced = PROFILE.model_copy(update={"prices": {"m": ModelPrice(input=10, output=100)}})
    provider.profile = priced
    rows: list[CallRecord] = []
    budget = Budget(5.0)
    result = LLMRunner(provider, budget=budget, recorder=rows.append).complete(REQ, purpose="t")
    assert result.text == "xin chào"  # the answer, never the reasoning
    assert (result.usage.input_tokens, result.usage.output_tokens) == tokens
    cost = (tokens[0] * 10 + tokens[1] * 100) / 1_000_000
    assert budget.spent_usd == pytest.approx(cost)
    assert [row.cost_usd for row in rows] == [pytest.approx(cost)]
    assert len(calls) == 1


@pytest.mark.parametrize("code", [408, 409, 429, "429", 502])
@pytest.mark.parametrize("place", ["status", "body", "choice", "partial", "beside"])
def test_a_passing_failure_is_retried_wherever_the_gateway_reports_it(
    place: str, code: int | str
) -> None:
    error = {"code": code, "message": "Provider disconnected"}
    partial = {"role": "assistant", "content": "xin"}
    bodies = {
        "status": json.dumps({"error": error}).encode(),
        "body": json.dumps({"id": "gen-1", "error": error}).encode(),
        "choice": _reply(finish_reason="error", error=error, message=None),
        "partial": _reply(finish_reason="error", error=error, message=partial),
        "beside": _reply(message=partial)[:-1] + b', "error": ' + json.dumps(error).encode() + b"}",
    }
    calls: list[int] = []

    def handler(_request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        if len(calls) > 1:
            return httpx2.Response(200, content=GOOD, headers={"content-type": "application/json"})
        status = int(code) if place == "status" else 200
        headers = {"content-type": "application/json"}
        return httpx2.Response(status, content=bodies[place], headers=headers)

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    provider = OpenAICompatProvider(PROFILE, client=make_client(PROFILE, "k", http_client=http))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(REQ, purpose="t").text == "xin chào"
    assert len(calls) == 2


@pytest.mark.parametrize("error", [{"code": 403, "message": "Input was flagged"}, None])
def test_a_reply_that_ended_in_an_error_is_not_taken_for_a_whole_one(error: object) -> None:
    partial = {"role": "assistant", "content": "xin"}
    provider, calls = _provider(
        (_reply(finish_reason="error", error=error, message=partial), "application/json")
    )
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    with pytest.raises(ProviderError) as err:
        runner.complete(REQ, purpose="t")
    assert not isinstance(err.value, FatalProviderError)  # this call only, not the address
    assert ("Input was flagged" in str(err.value)) is (error is not None)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        # The scene goes on to the spare model, or the route to its next one, as for the status.
        ({"code": 400, "message": "Content Exists Risk"}, RequestRejectedError),
        ({"code": 429, "type": "insufficient_quota"}, AccountError),
        ({"code": "insufficient_quota"}, AccountError),
        ({"code": 1008, "message": "a vendor's own number"}, ProviderError),
        ({"code": "9" * 5000}, ProviderError),
        ({"code": [502], "type": {}}, ProviderError),
    ],
)
def test_a_lasting_failure_inside_a_reply_is_not_retried(
    error: dict[str, object], kind: type[LLMError]
) -> None:
    provider, calls = _provider((json.dumps({"error": error}).encode(), "application/json"))
    with pytest.raises(LLMError) as err:
        LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None)).complete(REQ, purpose="t")
    assert type(err.value) is kind
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("limit", "code", "sent"),
    [(5.0, 502, 3), (0.05, 502, 2), (5.0, 403, 1)],  # out of tries, out of money, not retried
)
def test_a_failed_reply_that_states_a_cost_is_charged(limit: float, code: int, sent: int) -> None:
    body = _reply({"cost": 0.04}, finish_reason="error", error={"code": code})
    provider, calls = _provider((body, "application/json"))
    rows: list[CallRecord] = []
    budget = Budget(limit)
    retry = RetryPolicy(attempts=3, sleep=lambda _s: None)
    runner = LLMRunner(provider, budget=budget, recorder=rows.append, retry=retry)
    with pytest.raises(LLMError) as err:
        runner.complete(REQ, purpose="t")
    assert isinstance(err.value, BudgetExceededError) is (sent == 2)
    assert len(calls) == sent
    assert budget.spent_usd == pytest.approx(0.04 * sent)
    assert [row.cost_usd for row in rows] == [0.04] * sent  # one row for each reply


@pytest.mark.parametrize("body", [b'{"choices": {"a": 1}}', _reply(message="xin")])
def test_choices_of_an_unknown_shape_name_the_base_url(body: bytes) -> None:
    provider, _calls = _provider((body, "application/json"))
    with pytest.raises(FatalProviderError, match="Base URL"):
        provider.complete(REQ)
