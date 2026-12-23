"""Optionally call DeepSeek only at off-peak (half-price) hours."""

import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import is_deepseek_offpeak, seconds_until_offpeak
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.usecases.config import Settings

MON_PEAK = datetime(2026, 12, 7, 2, 30, tzinfo=UTC)  # Monday 02:30 UTC: peak until 04:00
SUN = datetime(2026, 12, 6, 2, 30, tzinfo=UTC)


def test_seconds_until_offpeak() -> None:
    assert seconds_until_offpeak(SUN) == 0
    assert seconds_until_offpeak(MON_PEAK) == 90 * 60  # 04:00
    assert seconds_until_offpeak(datetime(2026, 12, 7, 6, 0, tzinfo=UTC)) == 4 * 3600  # 10:00
    # Friday evening is off-peak, and so is the whole weekend
    assert is_deepseek_offpeak(datetime(2026, 12, 11, 20, 0, tzinfo=UTC))


def _translator(
    db: Path, clock: Callable[[], datetime], sleeps: list[float], **kw: object
) -> Translator:
    def sleep(seconds: float) -> bool:
        sleeps.append(seconds)
        return False  # not cancelled

    return Translator(
        db,
        runner=LLMRunner(MockProvider(responder=translator_responder)),
        model="deepseek-flash",
        offpeak_only=True,
        now=clock,
        sleep=sleep,
        **kw,  # type: ignore[arg-type]
    )


def test_peak_hours_pause_before_a_scene_and_resume_when_off_peak(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    clock = {"t": MON_PEAK}
    sleeps: list[float] = []

    def now() -> datetime:
        return clock["t"]

    translator = _translator(db, now, sleeps, concurrency=1)
    orig_sleep = translator._sleep

    def advancing(seconds: float) -> bool:
        clock["t"] += timedelta(seconds=seconds)
        return orig_sleep(seconds)

    translator._sleep = advancing
    stats = translator.translate_volume(vol)
    assert stats.segments_failed == 0 and stats.segments_written > 0
    assert sleeps and sum(sleeps) == pytest.approx(90 * 60)  # waited until 04:00, then ran
    assert max(sleeps) <= 60  # short naps, so a Stop click is noticed within a minute


def test_off_peak_and_other_providers_never_wait(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    sleeps: list[float] = []
    _translator(db, lambda: SUN, sleeps).translate_volume(vol)
    assert sleeps == []
    db2, _c2, vol2 = fixture_volume(tmp_path / "b")
    other = _translator(db2, lambda: MON_PEAK, sleeps)
    other.model = "gemini-3.8-flash"  # no half-price window to wait for
    other.translate_volume(vol2)
    assert sleeps == []


def test_stopping_during_the_wait_raises_cancelled(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    cancel = threading.Event()

    def stop_during_nap(_seconds: float) -> bool:
        cancel.set()  # the user clicked Stop during the nap
        return True

    t = Translator(
        db,
        runner=LLMRunner(MockProvider(responder=translator_responder)),
        model="deepseek-flash",
        offpeak_only=True,
        now=lambda: MON_PEAK,
        sleep=stop_during_nap,
        cancel=cancel,
    )
    with pytest.raises(Cancelled):
        t.translate_volume(vol)


def test_run_section_accepts_offpeak_only(tmp_path: Path) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text("[run]\noffpeak_only = true\n")
    assert Settings.load(cfg).offpeak_only is True
    assert Settings().offpeak_only is False


def test_phase1_asks_the_gate_before_every_paid_call(tmp_path: Path) -> None:
    from yomiflow.engines.prescan.phase1 import run_prescan

    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    seen: list[str] = []
    run_prescan(
        db,
        vol,
        map_runner=LLMRunner(mock),
        map_model="deepseek-flash",
        reduce_runner=LLMRunner(mock),
        reduce_model="deepseek-v4-pro",
        before_call=seen.append,
    )
    # cast, one map per chapter (2), reduce
    assert seen == ["deepseek-flash"] * 3 + ["deepseek-v4-pro"]


def test_service_gate_waits_only_for_deepseek_and_stops_on_cancel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from yomiflow.engines.prescan.phase1 import Cancelled as PrescanCancelled
    from yomiflow.usecases import services

    assert services.offpeak_gate(Settings(), threading.Event()) is None  # off by default
    settings = Settings(offpeak_only=True)
    cancel = threading.Event()
    gate = services.offpeak_gate(settings, cancel)
    assert gate is not None
    monkeypatch.setattr(services.runners, "_utcnow", lambda: SUN)
    gate("deepseek-flash")  # off-peak: no wait
    monkeypatch.setattr(services.runners, "_utcnow", lambda: MON_PEAK)
    gate("gemini-3.8-flash")  # another provider: no wait
    cancel.set()  # Stop during a DeepSeek peak wait
    with pytest.raises(PrescanCancelled):
        gate("deepseek-flash")
