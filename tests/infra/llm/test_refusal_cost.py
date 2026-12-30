"""A refused reply is billed like any other: its tokens reach the budget and the call log."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from support.llm_fakes import SAMPLE_REQ, FakeGenai, FakeOpenAI, make_completion
from support.llm_fakes import make_gemini_response as gemini_response

from yomiflow.infra.llm.anthropic import AnthropicNativeProvider
from yomiflow.infra.llm.errors import ConnectionLostError, RefusalError, TransientError
from yomiflow.infra.llm.gemini import GeminiProvider
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.pricing import Budget, cost_usd
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.llm.runtime import (
    CallRecord,
    LLMRunner,
    RetryPolicy,
    call_place,
    record_unanswered,
)
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.shared.errors import Cancelled

_ANTHROPIC = ProviderProfile(
    name="claude-native", kind="anthropic", base_url="https://api.anthropic.com/v1"
)


def test_refused_reply_is_charged_and_recorded() -> None:
    usage = Usage(input_tokens=1_000_000, cache_miss_tokens=1_000_000, output_tokens=10)
    rows: list[tuple[LLMResult | None, float, str | None]] = []
    budget = Budget(None)
    runner = LLMRunner(
        MockProvider([RefusalError("no", usage)]),
        budget=budget,
        recorder=lambda call: rows.append((call.result, call.cost_usd, call.error)),
    )
    req = LLMRequest(model="deepseek-flash", messages=(Message(role="user", content="x"),))
    with pytest.raises(RefusalError):
        runner.complete(req, purpose="translate.scene")
    [(result, cost, error)] = rows
    assert error == "RefusalError" and result is not None and result.usage == usage
    assert cost > 0 and budget.spent_usd == pytest.approx(cost)


def test_adapters_report_the_tokens_of_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(RefusalError) as openai_like:
        OpenAICompatProvider(
            PRESETS["deepseek"], client=FakeOpenAI(make_completion("content_filter"))
        ).complete(SAMPLE_REQ)
    with pytest.raises(RefusalError) as gemini:
        GeminiProvider(client=FakeGenai(gemini_response("SAFETY"))).complete(SAMPLE_REQ)
    claude = AnthropicNativeProvider(_ANTHROPIC, api_key="k")
    reply = {"stop_reason": "refusal", "usage": {"input_tokens": 7, "output_tokens": 2}}
    monkeypatch.setattr(claude, "_post", lambda *_a: reply)
    with pytest.raises(RefusalError) as anthropic:
        claude.complete(SAMPLE_REQ)
    for err in (openai_like, gemini, anthropic):
        assert err.value.usage is not None and err.value.usage.input_tokens > 0


@pytest.mark.parametrize("drop", [ConnectionResetError("reset"), BrokenPipeError("pipe")])
def test_anthropic_retries_a_connection_dropped_mid_reply(
    drop: OSError, monkeypatch: pytest.MonkeyPatch
) -> None:
    """urllib wraps only errors while sending; one while reading the reply comes out raw."""
    claude = AnthropicNativeProvider(_ANTHROPIC, api_key="k")
    outcomes: list[OSError | dict[str, Any]] = [
        drop,
        {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Chào."}]},
    ]

    def post(*_a: object) -> dict[str, Any]:
        out = outcomes.pop(0)
        if isinstance(out, OSError):
            raise out
        return out

    monkeypatch.setattr(claude, "_post", post)
    runner = LLMRunner(claude, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(SAMPLE_REQ, purpose="t").text == "Chào."

    monkeypatch.setattr(claude, "_post", lambda *_a: (_ for _ in ()).throw(drop))
    with pytest.raises(TransientError) as err:
        claude.complete(SAMPLE_REQ)
    assert not isinstance(err.value, ConnectionLostError)  # the server was there: full retries


def test_a_call_cut_short_by_the_end_of_the_program_is_written_down_once() -> None:
    sent, answer = threading.Event(), threading.Event()

    def slow(_request: LLMRequest) -> str:
        sent.set()
        assert answer.wait(10)
        return "late"

    rows: list[CallRecord] = []
    runner = LLMRunner(MockProvider(responder=slow), recorder=rows.append)
    # 3 million characters: a million tokens in; the answer has at most 1,000.
    text = Message(role="user", content="x" * 3_000_000)
    req = LLMRequest(model="deepseek-flash", messages=(text,), max_output_tokens=1_000)
    ended: list[BaseException] = []

    def ask() -> None:
        try:
            with call_place(7, 8):
                runner.complete(req, purpose="translate.scene")
        except Cancelled as exc:
            ended.append(exc)

    asking = threading.Thread(target=ask)
    asking.start()
    assert sent.wait(10)
    record_unanswered()
    record_unanswered()  # the timer and the normal end may both come to it
    [row] = rows
    assert (row.error, row.error_code) == ("UnansweredError", "llm_unanswered")
    assert (row.chapter_id, row.scene_id, row.result) == (7, 8, None)
    usage = Usage(input_tokens=1_000_000, cache_miss_tokens=1_000_000, output_tokens=1_000)
    assert row.cost_usd == pytest.approx(cost_usd("deepseek-flash", usage)) and row.cost_usd > 0
    answer.set()  # while the program is still busy ending: not counted again
    asking.join(10)
    assert ended and len(rows) == 1

    short = LLMRequest(model="m", messages=(Message(role="user", content="x"),))
    runner.complete(short, purpose="p")
    record_unanswered()
    assert len(rows) == 2  # an answered call leaves nothing behind
