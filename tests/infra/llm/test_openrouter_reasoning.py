"""OpenRouter's unified reasoning parameter, driven by GET /models metadata."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from support.llm_fakes import FakeOpenAI, make_completion

from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.price_cache import (
    PRICE_CACHE_NAME,
    cached_prices_for,
    cached_reasoning_for,
    save_provider_prices,
)
from yomiflow.infra.llm.profiles import PRESETS, ModelPrice, ModelReasoning
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking

MIMO = "xiaomi/mimo-v2.6-pro"
GEMINI = "google/gemini-3.8-flash"


def _req(model: str = MIMO, thinking: Thinking = "off") -> LLMRequest:
    return LLMRequest(
        model=model,
        messages=(Message(role="user", content="hi"),),
        thinking=thinking,
    )


def _provider(
    reasoning: dict[str, ModelReasoning] | None = None,
) -> tuple[OpenAICompatProvider, FakeOpenAI]:
    fake = FakeOpenAI(make_completion())
    provider = OpenAICompatProvider(PRESETS["openrouter"], client=fake, model_reasoning=reasoning)
    return provider, fake


def test_openrouter_preset_uses_the_openrouter_reasoning_style() -> None:
    assert PRESETS["openrouter"].thinking == "openrouter"


def test_off_disables_reasoning_for_an_optional_model() -> None:
    provider, fake = _provider({MIMO: ModelReasoning(mandatory=False)})
    provider.complete(_req())
    assert fake.completions.kwargs["extra_body"] == {"reasoning": {"enabled": False}}


def test_off_uses_the_lowest_effort_when_reasoning_is_mandatory() -> None:
    provider, fake = _provider(
        {GEMINI: ModelReasoning(mandatory=True, supported_efforts=("high", "medium", "low"))}
    )
    provider.complete(_req(GEMINI))
    assert fake.completions.kwargs["extra_body"] == {"reasoning": {"effort": "low"}}


def test_off_without_cached_metadata_falls_back_to_low() -> None:
    provider, fake = _provider()
    provider.complete(_req())
    assert fake.completions.kwargs["extra_body"] == {"reasoning": {"effort": "low"}}


@pytest.mark.parametrize(("thinking", "effort"), [("low", "low"), ("high", "high")])
def test_thinking_level_becomes_matching_effort(thinking: Thinking, effort: str) -> None:
    provider, fake = _provider({MIMO: ModelReasoning(mandatory=False)})
    provider.complete(_req(thinking=thinking))
    assert fake.completions.kwargs["extra_body"] == {"reasoning": {"effort": effort}}


def test_models_response_parses_reasoning_metadata() -> None:
    items = [
        SimpleNamespace(
            id=GEMINI,
            reasoning={
                "mandatory": True,
                "supported_efforts": ["high", "medium", "low"],
                "default_effort": "medium",
                "default_enabled": True,
            },
        ),
        SimpleNamespace(id=MIMO, reasoning={"mandatory": False}),
        SimpleNamespace(id="partial/model", reasoning={"supported_efforts": ["low"]}),
        SimpleNamespace(id="plain/model"),
    ]
    fake_client = SimpleNamespace(
        with_options=lambda **_kw: SimpleNamespace(models=SimpleNamespace(list=lambda: items))
    )
    provider = OpenAICompatProvider(PRESETS["openrouter"], client=fake_client)
    ids, _prices = provider.list_models_with_prices()
    assert ids == [GEMINI, "partial/model", "plain/model", MIMO]
    assert provider.last_model_reasoning == {
        GEMINI: ModelReasoning(mandatory=True, supported_efforts=("high", "medium", "low")),
        MIMO: ModelReasoning(mandatory=False),
    }


def test_price_cache_round_trips_reasoning_metadata(tmp_path: Path) -> None:
    cache = tmp_path / PRICE_CACHE_NAME
    prices = {MIMO: ModelPrice(input=0.5, output=2.0)}
    reasoning = {
        GEMINI: ModelReasoning(mandatory=True, supported_efforts=("high", "medium", "low")),
        MIMO: ModelReasoning(mandatory=False),
    }
    save_provider_prices(cache, "openrouter", prices, reasoning=reasoning)
    assert cached_prices_for(cache, "openrouter") == prices
    assert cached_reasoning_for(cache, "openrouter") == reasoning

    cache.write_text("{not valid json", encoding="utf-8")
    assert cached_prices_for(cache, "openrouter") == {}
    assert cached_reasoning_for(cache, "openrouter") == {}


def test_partial_cache_save_keeps_the_other_half(tmp_path: Path) -> None:
    cache = tmp_path / PRICE_CACHE_NAME
    prices = {MIMO: ModelPrice(input=0.5, output=2.0)}
    reasoning = {MIMO: ModelReasoning(mandatory=False)}
    save_provider_prices(cache, "openrouter", prices, reasoning=reasoning)

    save_provider_prices(cache, "openrouter", {}, reasoning=reasoning)
    assert cached_prices_for(cache, "openrouter") == prices
    save_provider_prices(cache, "openrouter", prices)
    assert cached_reasoning_for(cache, "openrouter") == reasoning


def test_cache_ignores_incomplete_reasoning_metadata(tmp_path: Path) -> None:
    cache = tmp_path / PRICE_CACHE_NAME
    cache.write_text(json.dumps({"openrouter": {"reasoning": {GEMINI: {}}}}), encoding="utf-8")
    assert cached_reasoning_for(cache, "openrouter") == {}
