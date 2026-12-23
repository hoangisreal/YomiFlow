"""Model capability flags (ADR-0008)."""

from dataclasses import dataclass, field

import pytest

from yomiflow.infra.llm.profiles import PRESETS, ModelCaps, ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.usecases.config import ConfigError, Settings


def test_defaults_and_presets() -> None:
    assert ModelCaps() == ModelCaps(
        temperature=True,
        max_output_tokens=True,
        json_mode=True,
        prompt_cache=False,
        reasoning=False,
    )
    assert PRESETS["anthropic"].caps.json_mode is False
    assert PRESETS["deepseek"].caps.reasoning and PRESETS["deepseek"].caps.prompt_cache
    agy = PRESETS["agy"].caps
    assert not (agy.temperature or agy.max_output_tokens or agy.json_mode)


def test_legacy_json_mode_key_still_works() -> None:
    p = ProviderProfile(name="x", base_url="https://x.test/v1", json_mode=False)  # type: ignore[call-arg]
    assert p.caps.json_mode is False
    assert p.json_mode is False


def test_config_caps_merge_over_preset_and_per_model() -> None:
    s = Settings.from_config(
        {
            "providers": {
                "deepseek": {
                    "caps": {"prompt_cache": False},
                    "model_caps": {"deepseek-flash": {"temperature": False}},
                }
            }
        }
    )
    ds = s.providers["deepseek"]
    assert ds.caps.prompt_cache is False
    assert ds.caps.reasoning is True  # untouched preset value survives the partial table
    assert ds.caps_for("deepseek-flash").temperature is False
    assert ds.caps_for("deepseek-v4-pro").temperature is True


def test_unknown_cap_is_rejected() -> None:
    with pytest.raises(ConfigError):
        Settings.from_config({"providers": {"deepseek": {"model_caps": {"m": {"vision": True}}}}})
    with pytest.raises(ConfigError):
        Settings.from_config({"providers": {"deepseek": {"caps": {"vision": True}}}})


@dataclass
class _Recording:
    profile: ProviderProfile
    name: str = "rec"
    seen: list[LLMRequest] = field(default_factory=list)

    def complete(self, request: LLMRequest) -> LLMResult:
        self.seen.append(request)
        return LLMResult(provider=self.name, model=request.model, text="ok", usage=Usage())


def _req(model: str) -> LLMRequest:
    return LLMRequest(
        model=model,
        messages=(Message(role="user", content="hi"),),
        temperature=0.7,
        max_output_tokens=4000,
        json_mode=True,
    )


def test_runner_drops_parameters_the_model_rejects() -> None:
    profile = ProviderProfile(
        name="plan",
        base_url="https://x.test/v1",
        model_caps={"m1": {"temperature": False, "max_output_tokens": False}},
    )
    provider = _Recording(profile)
    runner = LLMRunner(provider)
    runner.complete(_req("m1"), purpose="t")
    runner.complete(_req("m2"), purpose="t")
    first, second = provider.seen
    assert first.temperature is None and first.max_output_tokens is None
    assert first.json_mode is True  # the intent stays; the adapter decides native vs prompt
    assert second.temperature == 0.7 and second.max_output_tokens == 4000
