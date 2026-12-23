"""DeepSeek's off-peak half price (and the off-peak wait) belong to its own API. A gateway
serving the same model id is counted at the list price as a floor, so the budget still stops it."""

import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

from yomiflow.engines.prescan.phase1 import Cancelled
from yomiflow.infra.llm.pricing import cost_usd, price_for
from yomiflow.infra.llm.profiles import PRESETS, ModelPrice, ProviderProfile, vendor_of
from yomiflow.infra.llm.types import Usage
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings

OFFPEAK = datetime(2026, 12, 12, 12, tzinfo=UTC)  # a Saturday
PEAK = datetime(2026, 12, 15, 2, tzinfo=UTC)  # Tuesday 02:00 UTC


def test_vendor_comes_from_where_the_profile_calls() -> None:
    assert vendor_of(PRESETS["deepseek"]) == "deepseek"
    assert vendor_of(PRESETS["gemini"]) == "gemini"
    work = ProviderProfile(name="gemini-work", kind="gemini", api_key_env="GEMINI_WORK_KEY")
    assert vendor_of(work) == "gemini"
    mine = ProviderProfile(name="ds", base_url="https://api.deepseek.com/v1", api_key_env="K")
    assert vendor_of(mine) == "deepseek"
    gateway = ProviderProfile(name="opencode-go", base_url="https://gw.example/v1", api_key_env="K")
    assert vendor_of(gateway) == "gw.example"
    renamed = ProviderProfile(name="deepseek", base_url="https://gw.example/v1", api_key_env="K")
    assert vendor_of(renamed) == "gw.example"  # an override pointing at a gateway
    assert vendor_of(None) is None


def test_the_vendor_keeps_its_off_peak_half_price() -> None:
    peak = price_for("deepseek-flash", PEAK, vendor="deepseek")
    off = price_for("deepseek-flash", OFFPEAK, vendor="deepseek")
    assert peak is not None and off is not None and off.output == peak.output / 2


def test_a_gateway_pays_the_list_price_at_any_hour() -> None:
    peak = price_for("deepseek-flash", PEAK, vendor="deepseek")
    gateway_off = price_for("deepseek-flash", OFFPEAK, vendor="opencode-go")
    assert gateway_off == peak  # a floor: the budget still counts it, never at half
    usage = Usage(input_tokens=1000, cache_miss_tokens=1000, output_tokens=1000)
    assert cost_usd("deepseek-flash", usage, OFFPEAK, vendor="opencode-go") > 0


def test_declared_prices_still_win() -> None:
    extra = {"deepseek-flash": ModelPrice(input=1.0, output=2.0)}
    price = price_for("deepseek-flash", OFFPEAK, extra, vendor="opencode-go")
    assert price is not None and (price.input_miss, price.output) == (1.0, 2.0)


def test_off_peak_wait_only_for_deepseeks_own_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(services.runners, "_utcnow", lambda: PEAK)
    stop = threading.Event()
    stop.set()  # a wait would end at once with Cancelled
    gateway = ModelChoice.parse("opencode-go:deepseek-flash")
    settings = Settings(
        data_dir=tmp_path, offpeak_only=True, prescan_map=gateway, prescan_reduce=gateway
    )
    gate = services.offpeak_gate(settings, stop)
    assert gate is not None
    gate("deepseek-flash")  # no wait: the gateway has no half-price window
    own = ModelChoice.parse("deepseek:deepseek-flash")
    settings = settings.model_copy(update={"prescan_map": own, "prescan_reduce": own})
    gate = services.offpeak_gate(settings, stop)
    assert gate is not None
    with pytest.raises(Cancelled):
        gate("deepseek-flash")
    # Same model id through both: the stage on DeepSeek's own API still waits.
    mixed = settings.model_copy(update={"prescan_map": own, "prescan_reduce": gateway})
    gate = services.offpeak_gate(mixed, stop)
    assert gate is not None
    with pytest.raises(Cancelled):
        gate("deepseek-flash")
