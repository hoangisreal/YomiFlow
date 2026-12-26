"""Cost and time estimates from ratios measured on real runs."""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.llm.price_cache import save_provider_prices
from yomiflow.infra.llm.profiles import ModelPrice, ModelReasoning
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces import cli
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.estimate import (
    MIN_SPEED_CALLS,
    P2_OUT,
    REASONING,
    estimate_volume,
    phase1_cost,
    phase2_cost,
    reasoning_cost,
    reasoning_tokens,
)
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
    est = phase1_cost(Settings(), 70_593, now=SUNDAY)
    assert est is not None and est == pytest.approx(0.069, rel=0.30)


def test_chapters_that_failed_to_be_read_are_in_the_estimate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    chapters = [Chapter(f"c{n}.xhtml", f"C{n}", SCENE_BREAK_BODY) for n in range(4)]
    epub = build_epub(tmp_path / "b.epub", chapters)
    conn = connect(settings.db_path)
    vol = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    whole = estimate_volume(conn, settings, vol, now=SUNDAY)
    repo.add_event(conn, volume_id=vol, kind="prescan.done", payload={"map_failed": [2]})
    conn.commit()
    est = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert est.phase1_done and est.phase1_failed == 1
    assert est.phase1_tokens == round(est.source_tokens / 4)
    assert est.phase1_usd and whole.phase1_usd and 0 < est.phase1_usd < whole.phase1_usd
    assert 0 < est.phase1_minutes < whole.phase1_minutes
    assert cli.main(["--data-dir", str(settings.data_dir), "estimate", str(vol)]) == 0
    out = capsys.readouterr().out
    assert "1 failed chapters again" in out and "done already" not in out


def test_reasoning_adds_to_the_price_and_the_time(tmp_path: Path) -> None:
    # A level was chosen per step, yet the estimate stayed that of a model that does not reason.
    settings = Settings(data_dir=tmp_path / "d")
    vol = _volume(tmp_path, settings)
    conn = connect(settings.db_path)
    off = estimate_volume(conn, settings, vol, now=SUNDAY)
    settings.effort = StepEffort(translate="low", prescan_reduce="high")
    on = estimate_volume(conn, settings, vol, now=SUNDAY)
    assert on.reasoning and not off.reasoning
    assert off.phase1_usd and off.phase2_usd and on.phase1_usd and on.phase2_usd
    thought = reasoning_cost(
        settings, settings.translate, "translate", "low", on.untranslated_tokens, now=SUNDAY
    )
    assert thought and on.phase2_usd == pytest.approx(off.phase2_usd + thought)
    merged = reasoning_cost(
        settings, settings.prescan_reduce, "prescan_reduce", "high", on.source_tokens, now=SUNDAY
    )
    assert merged and on.phase1_usd == pytest.approx(off.phase1_usd + merged)
    more = REASONING["translate"][0][0] / P2_OUT
    assert on.phase2_minutes == pytest.approx(off.phase2_minutes * (1 + more))
    assert on.phase1_minutes > off.phase1_minutes


def test_reasoning_counts_at_the_level_the_model_gets() -> None:
    settings = Settings()

    def tokens(spec: str, level: Thinking) -> float:
        return reasoning_tokens(settings, ModelChoice.parse(spec), "translate", level, 1000)

    low, medium, high = (per_ktok for per_ktok, _ in REASONING["translate"])
    assert tokens("deepseek:deepseek-flash", "off") == 0
    assert tokens("deepseek:deepseek-flash", "medium") == low  # it has no medium
    assert tokens("deepseek:deepseek-flash", "high") == high
    assert tokens("gemini:gemini-3.8-flash", "medium") == medium
    assert tokens("mistral:mistral-large", "high") == 0  # it is never told a level
    # Off is low where the model cannot stop, and that is paid for.
    assert tokens("gemini:gemini-3.8-flash", "off") == low
    assert tokens("openai:gpt-5-mini", "off") == low
    assert tokens("openai:gpt-5.2", "off") == 0
    assert tokens("openai:gpt-4.1", "high") == 0  # it does not reason at all
    assert tokens("anthropic:claude-opus-5-6", "off") == low
    assert tokens("anthropic:claude-haiku-5-5", "off") == 0
    assert tokens("anthropic:claude-haiku-4-5", "high") == 0
    assert tokens("codex-cli:gpt-6", "off") == low
    assert tokens("agy:gemini-helium-medium", "off") == medium  # the name wins


def test_reasoning_on_openrouter_follows_its_model_list(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    low, medium, _ = (per_ktok for per_ktok, _ in REASONING["translate"])

    def tokens(model: str, level: Thinking) -> float:
        choice = ModelChoice(provider="openrouter", model=model)
        return reasoning_tokens(settings, choice, "translate", level, 1000)

    assert tokens("a/always", "off") == low  # nothing known yet: low is what is sent
    price = ModelPrice(input=1, output=1)
    save_provider_prices(
        settings.price_cache_file,
        "openrouter",
        {"a/always": price, "a/stops": price, "a/plain": price},
        {
            "a/always": ModelReasoning(mandatory=True, supported_efforts=("medium", "high")),
            "a/stops": ModelReasoning(mandatory=False),
        },
    )
    assert tokens("a/always", "off") == medium
    assert tokens("a/stops", "off") == 0 and tokens("a/stops", "low") == low
    assert tokens("a/plain", "low") == 0  # listed, and nothing said of reasoning


def test_reasoning_on_a_subscription_costs_no_money() -> None:
    settings = Settings()
    codex = ModelChoice.parse("codex-cli:gpt-6")
    assert reasoning_tokens(settings, codex, "review", "high", 1000) > 0
    assert reasoning_cost(settings, codex, "review", "high", 1000) == 0
