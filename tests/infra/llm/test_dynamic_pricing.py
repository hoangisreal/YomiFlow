"""Dynamic pricing: GET /models pricing extraction, price-cache.json, usage.cost and fallback."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from yomiflow.infra.llm.errors import BudgetExceededError
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.price_cache import (
    PRICE_CACHE_NAME,
    cached_prices_for,
    cached_reasoning_for,
    load_price_cache,
    save_provider_prices,
)
from yomiflow.infra.llm.pricing import Budget, cost_usd, estimate_cost, price_for
from yomiflow.infra.llm.profiles import PRESETS, ModelPrice, ModelReasoning
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings

REQ = LLMRequest(model="vendor/new-model", messages=(Message(role="user", content="hello"),))


def test_price_cache_round_trip_and_corrupt_file(tmp_path: Path) -> None:
    cache = tmp_path / PRICE_CACHE_NAME
    assert load_price_cache(cache) == {}
    assert cached_prices_for(cache, "openrouter") == {}

    save_provider_prices(
        cache,
        "openrouter",
        {"xiaomi/mimo-v2.6-pro": ModelPrice(input=0.5, output=2.0, cached_input=0.1)},
    )
    save_provider_prices(
        cache,
        "other",
        {"m1": ModelPrice(input=1.0, output=3.0)},
    )
    assert cached_prices_for(cache, "openrouter")["xiaomi/mimo-v2.6-pro"] == ModelPrice(
        input=0.5, output=2.0, cached_input=0.1
    )
    assert cached_prices_for(cache, "other")["m1"] == ModelPrice(input=1.0, output=3.0)

    cache.write_text("{not valid json", encoding="utf-8")
    assert load_price_cache(cache) == {}


def test_price_precedence_and_stripped_vendor_floor() -> None:
    peak = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    off = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)

    fetched = {
        "google/gemini-3.8-flash": ModelPrice(input=0.9, output=4.0, cached_input=0.2),
        "xiaomi/mimo-v2.6-pro": ModelPrice(input=0.5, output=2.0),
    }
    extra = {
        "google/gemini-3.8-flash": ModelPrice(input=1.1, output=5.0),
    }

    # config.toml extra wins over fetched cache
    p_extra = price_for(
        "google/gemini-3.8-flash", peak, extra=extra, vendor="openrouter", fetched=fetched
    )
    assert p_extra is not None and (p_extra.input_miss, p_extra.output) == (1.1, 5.0)

    # fetched cache wins over built-in PRICES
    p_fetched = price_for("google/gemini-3.8-flash", peak, vendor="openrouter", fetched=fetched)
    assert p_fetched is not None and (p_fetched.input_miss, p_fetched.output) == (0.9, 4.0)

    # stripped vendor/ suffix falls back to built-in list price, never DeepSeek off-peak on gateway
    p_floor_g = price_for("google/gemini-3.8-flash", peak, vendor="openrouter")
    assert p_floor_g is not None and (p_floor_g.input_miss, p_floor_g.output) == (0.75, 3.75)
    p_floor_ds_off = price_for("deepseek/deepseek-flash", off, vendor="openrouter")
    p_floor_ds_peak = price_for("deepseek/deepseek-flash", peak, vendor="openrouter")
    assert p_floor_ds_off == p_floor_ds_peak
    assert p_floor_ds_off is not None and p_floor_ds_off.output == 1.20

    # unknown model with no cache stays None
    assert price_for("xiaomi/mimo-v2.6-pro", peak, vendor="openrouter") is None
    # fetched cache prices brand-new models
    p_new = price_for("xiaomi/mimo-v2.6-pro", peak, vendor="openrouter", fetched=fetched)
    assert p_new is not None and (p_new.input_miss, p_new.input_hit, p_new.output) == (
        0.5,
        0.5,
        2.0,
    )


def test_openai_compat_extracts_model_prices_and_usage_cost() -> None:
    items = [
        SimpleNamespace(
            id="xiaomi/mimo-v2.6-pro",
            pricing={
                "prompt": "0.0000005",
                "completion": "0.000002",
                "input_cache_read": "0.0000001",
                "input_cache_write": "0.0000006",
            },
        ),
        SimpleNamespace(id="openrouter/auto", pricing={"prompt": "-1", "completion": "-1"}),
        SimpleNamespace(id="broken/model", pricing={"prompt": "abc", "completion": "0.000001"}),
        SimpleNamespace(id="no-pricing/model"),
    ]
    fake_client = SimpleNamespace(
        with_options=lambda **_kw: SimpleNamespace(models=SimpleNamespace(list=lambda: items)),
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_kw: SimpleNamespace(
                    model="xiaomi/mimo-v2.6-pro",
                    choices=[
                        SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content="ok"))
                    ],
                    usage=SimpleNamespace(
                        prompt_tokens=100,
                        completion_tokens=50,
                        model_extra={"cost": 0.0042},
                    ),
                )
            )
        ),
    )
    provider = OpenAICompatProvider(PRESETS["openrouter"], client=fake_client)
    ids, prices = provider.list_models_with_prices()
    assert ids == ["broken/model", "no-pricing/model", "openrouter/auto", "xiaomi/mimo-v2.6-pro"]
    assert prices == {
        "xiaomi/mimo-v2.6-pro": ModelPrice(input=0.5, output=2.0, cached_input=0.1, cache_write=0.6)
    }
    assert provider.list_models() == ids

    result = provider.complete(REQ)
    assert result.usage.cost_usd == pytest.approx(0.0042)


def test_usage_cost_overrides_table_and_enforces_budget_on_unpriced_model() -> None:
    u = Usage(input_tokens=1000, output_tokens=500, cost_usd=0.0123)
    assert cost_usd("totally-new/model", u) == pytest.approx(0.0123)
    assert estimate_cost("totally-new/model", 1000, 500) == 0.0

    class FakeProvider:
        name = "openrouter"
        profile = PRESETS["openrouter"]

        def complete(self, request: LLMRequest) -> LLMResult:
            return LLMResult(
                provider=self.name,
                model=request.model,
                text="ok",
                usage=Usage(input_tokens=100, output_tokens=50, cost_usd=0.6),
            )

    recorded: list[float] = []
    budget = Budget(1.0)
    runner = LLMRunner(
        FakeProvider(),
        budget=budget,
        recorder=lambda _p, _prov, _m, _r, cost, _err: recorded.append(cost),
    )
    # First call: 0.6 USD recorded (<= 1.0 cap)
    runner.complete(REQ, purpose="translate.scene")
    assert budget.spent_usd == pytest.approx(0.6)
    assert recorded == [pytest.approx(0.6)]
    # Second call: settles to 1.2 USD (> 1.0 cap)
    runner.complete(REQ, purpose="translate.scene")
    assert budget.spent_usd == pytest.approx(1.2)
    # Third call: BudgetExceededError stops the run
    with pytest.raises(BudgetExceededError):
        runner.complete(REQ, purpose="translate.scene")


def test_list_provider_models_caches_prices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings._config_file = tmp_path / "config.toml"

    class FakeOpenAI:
        def __init__(self, _profile: object) -> None:
            self.last_model_prices: dict[str, ModelPrice] = {}
            self.last_model_reasoning: dict[str, ModelReasoning] = {}

        def list_models(self) -> list[str]:
            self.last_model_prices = {"xiaomi/mimo-v2.6-pro": ModelPrice(input=0.5, output=2.0)}
            self.last_model_reasoning = {"xiaomi/mimo-v2.6-pro": ModelReasoning(mandatory=False)}
            return ["xiaomi/mimo-v2.6-pro"]

    monkeypatch.setattr(
        "yomiflow.infra.llm.openai_compat.OpenAICompatProvider",
        FakeOpenAI,
    )
    view = services.list_provider_models(settings, "openrouter")
    assert view.models == ["xiaomi/mimo-v2.6-pro"]
    assert view.prices_fetched == 1
    assert view.problem == ""
    assert cached_prices_for(settings.price_cache_file, "openrouter") == {
        "xiaomi/mimo-v2.6-pro": ModelPrice(input=0.5, output=2.0)
    }
    assert cached_reasoning_for(settings.price_cache_file, "openrouter") == {
        "xiaomi/mimo-v2.6-pro": ModelReasoning(mandatory=False)
    }

    # Estimate uses the cached price automatically
    choice = ModelChoice.parse("openrouter:xiaomi/mimo-v2.6-pro")
    assert (
        price_for(
            choice.model,
            fetched=cached_prices_for(settings.price_cache_file, choice.provider),
            vendor="openrouter",
        )
        is not None
    )
