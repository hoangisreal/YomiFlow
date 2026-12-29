"""Translating a volume again from nothing: what is kept, and what a stopped run goes on with."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from support.pipeline import make_runner, make_translator, run_mock_prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible
from yomiflow.engines.translate.audit import audit_volume_quality
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.reading import read_volume
from yomiflow.engines.translate.reviewer import resolve_open_issues
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli.output import ExitCode
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.services import translation

HAND = "Câu tôi tự dịch."


def _new(request: LLMRequest) -> str:
    return translator_responder(request).replace("VI·", "MỚI·")


def _use(monkeypatch: pytest.MonkeyPatch, mock: MockProvider) -> None:
    def runner(*_args: object, **_kw: object) -> LLMRunner:
        return make_runner(mock)

    monkeypatch.setattr(translation, "make_runner", runner)


def _library(tmp_path: Path) -> tuple[Settings, int, int]:
    """A translated volume with one line edited by hand (its id is the last value)."""
    db, conn, vol = fixture_volume(tmp_path / "made")
    mock = MockProvider(responder=translator_responder)
    run_mock_prescan(db, vol, mock)
    make_translator(db, mock).translate_volume(vol)
    hand = repo.list_segments(conn, volume_id=vol)[1]
    repo.set_human_translation(conn, segment_id=hand.id, text=HAND)
    settings = Settings(data_dir=tmp_path / "data", fallback=None)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("VACUUM INTO ?", (str(settings.db_path),))
    conn.close()
    return settings, vol, hand.id


def _stops_after_one_scene(settings: Settings) -> Callable[..., Translator]:
    """The real engine, stopped the way Ctrl-C stops it."""

    def build(_settings: Settings, _vol: int, **_kw: object) -> Translator:
        calls = 0

        def answer(request: LLMRequest) -> str:
            nonlocal calls
            calls += 1
            if calls > 1:
                raise KeyboardInterrupt
            return _new(request)

        runner = make_runner(MockProvider(responder=answer))
        return Translator(settings.db_path, runner=runner, model="m", concurrency=1)

    return build


def _rows(settings: Settings, vol: int) -> dict[int, repo.TranslationRow]:
    with open_db(settings.db_path) as conn:
        return repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])


def test_every_machine_line_is_new_and_the_hand_edit_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, hand = _library(tmp_path)
    before = _rows(settings, vol)
    lines = services.start_over(settings, vol)
    assert lines == len(before) - 1
    # The old text is still there to read; it no longer counts as this volume's translation.
    waiting = services.volume_summary(settings, vol)
    assert {i: t.text for i, t in _rows(settings, vol).items()} == {
        i: t.text for i, t in before.items()
    }
    assert (waiting.translated, waiting.stale, waiting.left_out) == (1, lines, 0)
    assert sum(c.translated for c in waiting.chapter_progress) == 1
    assert waiting.volume.status == "translating"

    mock = MockProvider(responder=_new)
    _use(monkeypatch, mock)
    stats = services.translate(settings, vol)
    # The same model with the same prompt: its cached answers are the text being replaced.
    assert (stats.segments_written, stats.segments_cached, stats.segments_failed) == (lines, 0, 0)
    after = _rows(settings, vol)
    assert after[hand].text == HAND and after[hand].human_locked
    assert all("MỚI·" in t.text for i, t in after.items() if i != hand)
    done = services.volume_summary(settings, vol)
    assert (done.translated, done.stale) == (done.segments, 0)
    assert done.volume.status == "translated"
    calls = len(mock.calls)
    services.translate(settings, vol)
    assert len(mock.calls) == calls


def test_a_stopped_run_goes_on_without_paying_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    settings = settings.model_copy(update={"concurrency": 1})
    lines = services.start_over(settings, vol)
    cancel = threading.Event()

    def one_scene(request: LLMRequest) -> str:
        cancel.set()
        return _new(request)

    first = MockProvider(responder=one_scene)
    _use(monkeypatch, first)
    with pytest.raises(Cancelled):
        services.translate(settings, vol, cancel=cancel)
    written = sum("MỚI·" in t.text for t in _rows(settings, vol).values())
    assert 0 < written < lines and services.volume_summary(settings, vol).stale == lines - written

    second = MockProvider(responder=_new)
    _use(monkeypatch, second)
    stats = services.translate(settings, vol)
    assert stats.segments_written == lines - written
    assert services.volume_summary(settings, vol).stale == 0


def test_a_line_that_fails_again_keeps_its_old_text_and_is_asked_next_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        bad = repo.list_segments(conn, volume_id=vol)[3]
    old = _rows(settings, vol)[bad.id].text
    lines = services.start_over(settings, vol)

    def without_it(request: LLMRequest) -> str:
        reply = _new(request).splitlines()
        return "\n".join(x for x in reply if not x.startswith(f"[{bad.ordinal}]")) or "Không."

    _use(monkeypatch, MockProvider(responder=without_it))
    stats = services.translate(settings, vol)
    # The line before it is doubted too: the model may have merged the two.
    failed = stats.segments_failed
    assert 1 <= failed <= 2 and stats.segments_written == lines - failed
    row = _rows(settings, vol)[bad.id]
    summary = services.volume_summary(settings, vol)
    assert row.text == old and (summary.stale, summary.left_out) == (failed, failed)
    with open_db(settings.db_path) as conn:
        issues = repo.list_qa_issues(conn, volume_id=vol)
    assert bad.id in [i.segment_id for i in issues if i.code == "stale"]

    _use(monkeypatch, MockProvider(responder=_new))
    assert services.translate(settings, vol).segments_written == failed
    assert "MỚI·" in _rows(settings, vol)[bad.id].text


def test_reading_ahead_again_drops_only_its_checkpoints(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    assert not planning.plan(settings, vol).needs_prescan
    services.start_over(settings, vol)
    assert not planning.plan(settings, vol).needs_prescan
    services.start_over(settings, vol, "reread")
    assert planning.plan(settings, vol).needs_prescan
    with open_db(settings.db_path) as conn:
        left = conn.execute("SELECT COUNT(*) FROM prescan_result").fetchone()[0]
        assert left == 0 and repo.prescan_done(conn, vol, dry_run=False) is None
        # The notebook itself, with what the reader wrote in it, is not touched.
        assert load_bible(conn, 1).characters


def test_the_price_is_known_before_anything_changes(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    done = planning.plan(settings, vol).step_usd["translate"]
    again = planning.plan(settings, vol, start_over="keep")
    reread = planning.plan(settings, vol, start_over="reread")
    assert done == 0 and (again.step_usd["translate"] or 0) > 0
    assert not again.needs_prescan and reread.needs_prescan
    assert (reread.step_usd["prescan"] or 0) > 0
    assert services.volume_summary(settings, vol).stale == 0


def test_a_dry_run_cannot_start_a_translated_volume_over(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    with pytest.raises(StoreError, match="chạy thử"):
        services.start_over(settings.all_on("echo"), vol)
    assert services.volume_summary(settings, vol).stale == 0


def test_an_automatic_run_that_only_lacked_its_book_is_not_free_to_start_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    monkeypatch.setattr(services, "only_export_left", lambda *_a: True)
    monkeypatch.setattr(planning, "RANGE", (1e4, 2e4))  # the tiny book costs less than a cent
    assert planning.plan(settings, vol, mode="auto").high_usd == 0
    again = planning.plan(settings, vol, mode="auto", start_over="keep")
    assert (again.high_usd or 0) > 0 and (again.high_minutes or 0) > 0


def test_the_same_request_goes_on_and_another_one_starts_anew(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    assert services.unfinished_start_over(settings, vol) is None
    lines = services.start_over(settings, vol)
    assert services.unfinished_start_over(settings, vol) == lines
    assert services.unfinished_start_over(settings, vol, "reread") is None
    other = settings.model_copy(update={"translate": ModelChoice.parse("deepseek:other")})
    assert services.unfinished_start_over(other, vol) is None
    with open_db(settings.db_path) as conn:
        first = [repo.list_chapters(conn, vol)[0].id]
    assert services.unfinished_start_over(settings, vol, chapter_ids=first) is None
    _use(monkeypatch, MockProvider(responder=_new))
    services.translate(settings, vol)
    assert services.unfinished_start_over(settings, vol) is None  # done: asking again is new


def test_what_is_left_is_counted_in_the_chapters_asked_for(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        one, two = (
            [s.id for s in repo.list_segments(conn, chapter_id=c.id)]
            for c in repo.list_chapters(conn, vol)
        )
        first = [repo.list_chapters(conn, vol)[0].id]
        repo.clear_machine_translations(conn, segment_ids=two[:1])  # it never had one
    services.start_over(settings, vol)
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE translation SET flag = NULL")  # as if every marked line was done
    assert services.unfinished_start_over(settings, vol) == 1
    services.start_over(settings, vol, chapter_ids=first)
    left = services.unfinished_start_over(settings, vol, chapter_ids=first)
    assert left == len(one) - 1  # the hand edit is in this chapter
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE translation SET flag = NULL")
    assert services.unfinished_start_over(settings, vol, chapter_ids=first) is None


def test_the_command_run_twice_pays_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, vol, _hand = _library(tmp_path)
    argv = ["--data-dir", str(settings.data_dir), "--yes", "translate", str(vol)]
    argv += ["--start-over", "keep"]
    with monkeypatch.context() as patch:
        patch.setattr(translation, "translator", _stops_after_one_scene(settings))
        assert cli.main(argv) == ExitCode.INTERRUPTED
    written = sum("MỚI·" in t.text for t in _rows(settings, vol).values())
    assert written > 0
    mock = MockProvider(responder=_new)
    _use(monkeypatch, mock)
    capsys.readouterr()
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert "going on with the earlier start-over" in out
    asked = "".join(c.messages[-1].content for c in mock.calls)
    with open_db(settings.db_path) as conn:
        total = len(repo.list_segments(conn, volume_id=vol)) - 1
    assert f"translated {total - written} segments" in out and asked
    with open_db(settings.db_path) as conn:
        repo.flag_restart(conn, segment_ids=[repo.list_segments(conn, volume_id=vol)[3].id])
    assert cli.main([*argv, "--fresh"]) == 0  # one stubborn line does not block a new start
    assert f"translated {total} segments" in capsys.readouterr().out


def test_a_reimport_keeps_a_start_over_going(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    lines = services.start_over(settings, vol, "reread")
    new = services.reimport(settings, vol, tmp_path / "made" / "src.epub", force=True).volume_id
    with open_db(settings.db_path) as conn:
        assert repo.get_volume(conn, new).status == "translating"
        assert not repo.phase1_done(conn, new)  # the second reading is still to come
    assert services.unfinished_start_over(settings, new, "reread") == lines


def test_a_hand_edit_from_another_volume_settles_a_marked_line(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    lines = services.start_over(settings, vol)
    with open_db(settings.db_path) as conn:
        line = next(
            s
            for s in repo.list_segments(conn, volume_id=vol)
            if not repo.get_translations(conn, [s.id])[s.id].human_locked
        )
        series = repo.get_volume(conn, vol).series_id
        conn.execute(
            "INSERT INTO human_override (series_id, source_hash, text) VALUES (?, ?, ?)",
            (series, line.source_hash, HAND),
        )
        repo.apply_overrides(conn, volume_id=vol)
        row = repo.get_translations(conn, [line.id])[line.id]
        assert (row.human_locked, row.flag, row.text) == (True, None, HAND)
    assert (services.unfinished_start_over(settings, vol) or 0) < lines


def test_no_step_pays_to_edit_text_that_is_about_to_go(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    services.start_over(settings, vol)
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vol)[3]
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            segment_ids=[line.id],
            issues=[(line.id, "warning", "pronoun", "sai xưng hô")],
        )
    mock = MockProvider(responder=_new)
    _use(monkeypatch, mock)
    services.fix_pronouns(settings, vol, standalone=True)
    redone = services.retranslate_segments(settings, vol, [line.id])
    assert mock.calls == [] and redone.skipped_untranslated == 1
    _actions, rejected, _rounds = resolve_open_issues(settings.db_path, make_runner(mock), "m", vol)
    assert mock.calls == [] and rejected == 0


def test_only_a_new_translation_replaces_a_line_left_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A re-translation stopped or was refused: polishing the old text cost money, and took off
    the mark that asks before exporting it."""
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vol)[3]
        repo.flag_stale(conn, segment_ids=[line.id])
        issues = [(line.id, "warning", code, "sai") for code in ("pronoun", "stale")]
        repo.replace_qa_issues(conn, volume_id=vol, segment_ids=[line.id], issues=issues)
    mock = MockProvider(responder=_new)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    for alone in (True, False):
        services.fix_pronouns(settings, vol, standalone=alone)
    resolve_open_issues(settings.db_path, make_runner(mock), "m", vol)
    assert mock.calls == []
    services.refine(settings, vol, mode="editor", policy="all")
    asked = "".join(c.messages[-1].content for c in mock.calls)
    assert asked and line.source_text not in asked  # the lines beside it are still edited
    services.refine(settings, vol, mode="session", policy="all", force=True)
    assert _rows(settings, vol)[line.id].flag == "stale"
    services.retranslate_segments(settings, vol, [line.id])
    row = _rows(settings, vol)[line.id]
    assert "MỚI·" in row.text and row.flag is None


@pytest.mark.parametrize("step", [read_volume, audit_volume_quality])
def test_a_review_does_not_judge_text_that_is_about_to_go(
    tmp_path: Path, step: Callable[..., object]
) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        old, *_others, kept = repo.list_segments(conn, volume_id=vol)[3:6]
        repo.flag_stale(conn, segment_ids=[old.id])
    mock = MockProvider(responder=lambda _request: "{}")
    step(settings.db_path, make_runner(mock), "m", vol)
    asked = "".join(c.messages[-1].content for c in mock.calls)
    assert kept.source_text in asked and old.source_text not in asked


def test_a_line_translated_again_with_the_same_words_is_still_proofread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vol)[3]
        repo.flag_stale(conn, segment_ids=[line.id])
    mock = MockProvider(responder=lambda _request: "OK")
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    services.refine(settings, vol, mode="editor", policy="all")
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE translation SET flag = NULL WHERE segment_id = ?", (line.id,))
    before = len(mock.calls)
    services.refine(settings, vol, mode="editor", policy="all")
    [call] = mock.calls[before:]  # its scene, and no other
    assert line.source_text in call.messages[-1].content
