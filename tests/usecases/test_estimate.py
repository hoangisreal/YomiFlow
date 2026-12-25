"""Cost and time estimates from ratios measured on real runs."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces import cli
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.estimate import MIN_SPEED_CALLS, P2_OUT, estimate_volume, phase2_cost
from yomiflow.usecases.library.importing import import_epub

SUNDAY = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)  # DeepSeek off-peak all day
MONDAY_PEAK = datetime(2026, 12, 7, 2, 0, tzinfo=UTC)


def _volume(tmp_path: Path, settings: Settings) -> int:
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    return import_epub(connect(settings.db_path), epub, books_dir=settings.books_dir, series="S")


def test_phase2_estimate_is_within_30_percent_of_the_measured_run() -> None:
    # Benchmark v0 (deepseek-flash, off-peak prices): 18,726 source tokens cost 0.030.
    est = phase2_cost("deepseek-flash", 18_726, now=SUNDAY)
    peak = phase2_cost("deepseek-flash", 18_726, now=MONDAY_PEAK)
    assert est is not None and peak is not None
    assert est == pytest.approx(0.030, rel=0.30)
    assert peak == pytest.approx(2 * est, rel=0.1)
    assert phase2_cost("no-such-model", 18_726, now=SUNDAY) is None  # no price: say so


def test_volume_estimate_shrinks_as_segments_get_translated(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d")
    vol = _volume(tmp_path, settings)
    conn = connect(settings.db_path)
    before = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert before.untranslated_tokens == before.source_tokens > 0
    assert (
        before.phase1_usd and before.phase1_usd > 0 and before.phase2_usd and before.phase2_usd > 0
    )
    assert before.unpriced == []
    for s in repo.list_segments(conn, volume_id=vol)[:4]:
        repo.write_machine_translation(
            conn,
            segment_id=s.id,
            text="VI " + s.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    after = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert after.untranslated_tokens < before.untranslated_tokens
    assert after.phase2_usd is not None and before.phase2_usd is not None
    assert after.phase2_usd < before.phase2_usd and after.phase1_usd == before.phase1_usd
    assert after.phase2_minutes < before.phase2_minutes


def test_dry_run_output_still_counts_as_untranslated(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d")
    vol = _volume(tmp_path, settings)
    conn = connect(settings.db_path)
    for s in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn, segment_id=s.id, text=s.source_text, origin="llm", model="echo", cache_key=None
        )
    est = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert est.untranslated_tokens == est.source_tokens > 0
    dry = estimate_volume(conn, settings.all_on("echo"), vol, now=SUNDAY)
    assert dry.untranslated_tokens == 0


def test_unpriced_models_are_named_not_counted_as_free(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d").all_on("deepseek", "no-such-model")
    vol = _volume(tmp_path, settings)
    est = estimate_volume(connect(settings.db_path), settings, vol, now=SUNDAY)
    assert est.phase2_usd is None and "deepseek:no-such-model" in est.unpriced


def test_subscription_models_are_not_unpriced(tmp_path: Path) -> None:
    # A plan's quota is not money: the budget has nothing to count (runtime._check_priced), so
    # the app must not warn, nor ask twice, that the cap cannot stop it.
    settings = Settings(data_dir=tmp_path / "d").all_on("codex-cli", "gpt-6-luna")
    vol = _volume(tmp_path, settings)
    est = estimate_volume(connect(settings.db_path), settings, vol, now=SUNDAY)
    assert est.unpriced == []
    # Not free and not local either: the estimate names it as what it is.
    assert est.quota == ["codex-cli:gpt-6-luna"] and est.phase2_usd is None and est.local == []


def test_estimate_knows_dry_runs_and_a_finished_phase1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: a dry run was "~21 min" with an off-peak tip, and Phase 1 was
    # priced again after prescan.
    data = ["--data-dir", str(tmp_path / "d")]
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    assert cli.main([*data, "import", str(epub), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "estimate", "1"]) == 0
    out = capsys.readouterr().out
    assert "dry run" in out and "min" not in out and "off-peak" not in out
    settings = Settings(data_dir=tmp_path / "d")
    conn = connect(settings.db_path)
    repo.add_event(conn, volume_id=1, kind="prescan.done", payload={"dry_run": False})
    est = estimate_volume(conn, settings, 1, now=SUNDAY)
    assert est.phase1_done and est.phase1_usd == 0 and est.phase1_minutes == 0


def test_cli_estimate_prints_cost_and_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d")]
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    assert cli.main([*data, "import", str(epub), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "estimate", "1"]) == 0
    out = capsys.readouterr().out
    assert "Phase 1" in out and "Phase 2" in out and "USD" in out and "min" in out


def test_a_local_model_costs_nothing_and_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before: Ollama showed "no price known" and a cap warning for a model on this machine.
    settings = Settings(data_dir=tmp_path / "d").all_on("ollama", "qwen3:8b")
    vol = _volume(tmp_path, settings)
    est = estimate_volume(connect(settings.db_path), settings, vol, now=SUNDAY)
    assert est.phase1_usd == 0 and est.phase2_usd == 0
    assert est.unpriced == [] and est.local == ["ollama:qwen3:8b"]


def test_time_follows_the_measured_speed_of_the_model(tmp_path: Path) -> None:
    # Before: every model got deepseek-flash's speed; a slow local model looked quick.
    settings = Settings(data_dir=tmp_path / "d")
    vol = _volume(tmp_path, settings)
    conn = connect(settings.db_path)
    guess = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert not guess.measured_speed
    for _ in range(MIN_SPEED_CALLS):
        repo.record_llm_call(
            conn,
            volume_id=vol,
            purpose="translate.scene",
            provider="deepseek",
            model="deepseek-flash",
            output_tokens=1000,
            latency_ms=20_000,  # 20 ms per output token
        )
    est = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert est.measured_speed
    serial = 0.020 * P2_OUT  # seconds per 1,000 source tokens, one chapter at a time
    assert est.phase2_minutes == pytest.approx(est.untranslated_tokens / 1000 * serial / 60)


def test_series_estimate_adds_up_its_volumes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before: a whole series could only be priced volume by volume.
    data = ["--data-dir", str(tmp_path / "d")]
    for n in (1, 2):
        body = SCENE_BREAK_BODY + f"<p>Only in volume {n}.</p>"
        epub = build_epub(tmp_path / f"v{n}.epub", [Chapter("c.xhtml", "C", body)], title=f"V{n}")
        assert cli.main([*data, "import", str(epub), "--series", "Saga", "--volume", str(n)]) == 0
    capsys.readouterr()
    assert cli.main([*data, "estimate", "--series", "saga"]) == 0
    out = capsys.readouterr().out
    assert "T01" in out and "T02" in out and "series total" in out
    settings = Settings(data_dir=tmp_path / "d")
    whole = services.estimate_series(settings, "Saga")
    one = estimate_volume(connect(settings.db_path), settings, 1)
    assert [e.volume_id for e in whole.volumes] == [1, 2]
    each = [(e.phase1_usd or 0) + (e.phase2_usd or 0) for e in whole.volumes]
    assert whole.total_usd == pytest.approx(sum(each)) and each[0] == pytest.approx(
        (one.phase1_usd or 0) + (one.phase2_usd or 0)
    )
    with pytest.raises(SystemExit):
        cli.main([*data, "estimate"])  # a volume or --series


def test_phase1_estimate_is_within_30_percent_of_the_measured_run() -> None:
    # Benchmark book (70,593 source tokens), deepseek-flash map + deepseek-v4-pro reduce, off-peak:
    # a full Phase 1 run cost about 0.069 USD (cast 0.002, map 0.045, reduce 0.022).
    from yomiflow.usecases.estimate import phase1_cost

    est = phase1_cost(Settings(), 70_593, now=SUNDAY)
    assert est is not None and est == pytest.approx(0.069, rel=0.30)
