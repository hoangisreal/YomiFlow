"""The four effort levels on every vendor: none sent that a model refuses (ADR-0008)."""

from typing import get_args

import pytest

from yomiflow.infra.llm import gemini
from yomiflow.infra.llm.anthropic import thinking_fields
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.profiles import PRESETS, ModelReasoning, nearest_effort
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking

REQ = LLMRequest(model="m", messages=(Message(role="user", content="[1] Hello"),))


@pytest.mark.parametrize(
    ("asked", "takes", "sent"),
    [
        ("medium", ("low", "medium", "high", "xhigh"), "medium"),
        ("medium", ("low", "high", "max"), "low"),  # never up: that costs more than was asked
        ("low", ("high", "max"), "high"),  # nothing lower: the least the model does
        ("high", ("ultra", "persistent"), None),
        ("high", (), None),
    ],
)
def test_the_nearest_level_goes_down(asked: str, takes: tuple[str, ...], sent: str | None) -> None:
    assert nearest_effort(asked, takes) == sent


def _sent(preset: str, model: str, level: Thinking, info: ModelReasoning | None = None) -> object:
    provider = OpenAICompatProvider(PRESETS[preset], client=object())
    provider.model_reasoning = {model: info} if info else {}
    kwargs = provider._thinking_kwargs(REQ.model_copy(update={"model": model, "thinking": level}))
    extra = kwargs.get("extra_body", {})
    return kwargs.get("reasoning_effort") or extra.get("reasoning") or extra.get("thinking")


@pytest.mark.parametrize(
    ("model", "sent"),
    [
        ("gpt-5.2", "none"),
        ("gpt-5", "low"),  # says "medium" to itself when nothing is said
        ("gpt-5-mini", "low"),
        ("o4-mini", "low"),
        ("gpt-6.1-terra", "low"),
        ("gpt-4.1", None),  # does not reason: the field would be a 400
        ("gpt-5-chat-latest", None),
    ],
)
def test_off_on_openai_stops_or_is_low(model: str, sent: str | None) -> None:
    assert _sent("openai", model, "off") == sent


@pytest.mark.parametrize("model", ["gpt-4.1", "gpt-4o-mini", "gpt-5.2-chat-latest"])
@pytest.mark.parametrize("level", get_args(Thinking))
def test_a_model_without_reasoning_is_told_nothing(model: str, level: Thinking) -> None:
    assert _sent("openai", model, level) is None


def test_medium_on_each_vendor() -> None:
    assert _sent("openai", "gpt-5.2", "medium") == "medium"
    assert _sent("deepseek", "deepseek-flash", "medium") == "low"  # it has no medium
    few = ModelReasoning(mandatory=True, supported_efforts=("high", "low"))
    assert _sent("openrouter", "a/b", "medium", few) == {"effort": "low"}
    assert _sent("openrouter", "a/b", "medium") == {"effort": "medium"}
    assert thinking_fields("claude-sonnet-5-5", "medium")["output_config"] == {"effort": "medium"}
    assert set(gemini._THINKING_LEVEL) == set(get_args(Thinking))


def test_a_runner_with_its_own_level_overrides_the_request() -> None:
    mock = MockProvider(responder=lambda _r: "ok")
    low = REQ.model_copy(update={"thinking": "low"})
    LLMRunner(mock, thinking="medium").complete(low, purpose="p")
    LLMRunner(mock).complete(low, purpose="p")
    assert [c.thinking for c in mock.calls] == ["medium", "low"]
