"""Taking books back to untranslated (ADR-0007): what goes, what stays, and that the next run really
asks a model again."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from support.pipeline import make_runner, make_translator, run_mock_prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.engines.translate.audit import AUDIT_EVENT
from yomiflow.engines.translate.reviewer import AUTO_FIX_EVENT
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import backup_db, open_db
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services import ResetAsk, resets, translation
from yomiflow.usecases.services.exports import export_current
from yomiflow.usecases.services.locks import volume_lock

HAND = "Câu tôi tự dịch, đủ dài để cả bộ cùng nhớ."


def _library(tmp_path: Path) -> tuple[Settings, int, int]:
    """A translated and exported volume with one long line edited by hand (the last value)."""
    db, conn, vol = fixture_volume(tmp_path / "made")
    mock = MockProvider(responder=translator_responder)
    run_mock_prescan(db, vol, mock)
    repo.approve_bible(conn, vol)
    make_translator(db, mock).translate_volume(vol)
    hand = next(
        s
        for s in repo.list_segments(conn, volume_id=vol)
        if len(s.plain_text) >= repo.OVERRIDE_MIN_CHARS
    )
    repo.set_human_translation(conn, segment_id=hand.id, text=HAND)
    settings = Settings(data_dir=tmp_path / "data", fallback=None)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("VACUUM INTO ?", (str(settings.db_path),))
    conn.close()
    with open_db(settings.db_path) as c:
        repo.add_event(c, volume_id=vol, kind="export", payload={"output": "x.epub"})
        repo.add_event(c, volume_id=vol, kind=AUDIT_EVENT, payload={})
    return settings, vol, hand.id


def _rows(settings: Settings, vol: int) -> dict[int, repo.TranslationRow]:
    with open_db(settings.db_path) as conn:
        return repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])


def _count(conn: sqlite3.Connection, table: str) -> int:
    counts = {
        "cache": "SELECT COUNT(*) FROM translation_cache",
        "turns": "SELECT COUNT(*) FROM scene_turn",
        "prescan": "SELECT COUNT(*) FROM prescan_result",
        "issues": "SELECT COUNT(*) FROM qa_issue",
        "attempts": "SELECT COUNT(*) FROM translation_attempt",
        "overrides": "SELECT COUNT(*) FROM human_override",
    }
    return int(conn.execute(counts[table]).fetchone()[0])


def _translate(
    settings: Settings, vol: int, monkeypatch: pytest.MonkeyPatch
) -> tuple[MockProvider, int]:
    """Translate again with the model that wrote the old text; (calls, lines from the cache)."""
    mock = MockProvider(responder=translator_responder)

    def runner(*_args: object, **_kw: object) -> LLMRunner:
        return make_runner(mock)

    monkeypatch.setattr(translation, "make_runner", runner)
    return mock, services.translate(settings, vol).segments_cached


def test_a_whole_volume_is_as_after_the_import_but_for_hand_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, hand = _library(tmp_path)
    before = _rows(settings, vol)
    with open_db(settings.db_path) as conn:
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[(None, "warning", "glossary_drift", "x"), (hand, "warning", "length", "y")]
            + [(i, "warning", "length", "z") for i in before if i != hand],
        )
        attempts = _count(conn, "attempts")
        notebook = load_bible(conn, 1)
    ask = ResetAsk(volume_ids=[vol])
    preview = services.reset_preview(settings, ask)
    assert (preview.lines, preview.hand_edits, preview.notebooks) == (len(before) - 1, 1, [])
    assert services.library(settings)[0].exported

    done = services.reset(settings, ask)
    assert (done.lines, done.hand_edits, done.backup) == (len(before) - 1, 0, None)
    assert {i: t.text for i, t in _rows(settings, vol).items()} == {hand: HAND}
    [card] = services.library(settings)
    assert (card.status, card.translated, card.exported) == ("imported", 1, False)
    assert services.last_export(settings, vol)[0].report is None
    assert services.last_review_report(settings, vol).report is None
    with open_db(settings.db_path) as conn:
        assert not repo.phase1_done(conn, vol)
        assert not export_current(conn, settings, vol)
        assert [_count(conn, t) for t in ("cache", "turns", "prescan")] == [0, 0, 0]
        assert [i.segment_id for i in repo.list_qa_issues(conn, volume_id=vol)] == [hand]
        assert _count(conn, "attempts") == attempts  # what was written can still be read
        assert load_bible(conn, 1) == notebook
    run_mock_prescan(settings.db_path, vol, MockProvider(responder=translator_responder))
    mock, cached = _translate(settings, vol, monkeypatch)
    assert mock.calls and cached == 0
    after = _rows(settings, vol)
    assert after[hand].text == HAND and len(after) == len(before)


def test_hand_edits_go_only_when_asked_after_a_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, hand = _library(tmp_path)
    done = services.reset(settings, ResetAsk(volume_ids=[vol], hand_edits=True))
    assert done.hand_edits == 1 and _rows(settings, vol) == {}
    assert done.backup is not None and Path(done.backup).is_relative_to(settings.data_dir)
    with open_db(Path(done.backup)) as copy:
        assert repo.get_translations(copy, [hand])[hand].text == HAND
    with open_db(settings.db_path) as conn:
        assert _count(conn, "overrides") == 0
        assert HAND in {a.text for a in repo.list_attempts(conn, hand)}
    # Nothing puts it back.
    run_mock_prescan(settings.db_path, vol, MockProvider(responder=translator_responder))
    _translate(settings, vol, monkeypatch)
    assert not _rows(settings, vol)[hand].human_locked


def test_one_chapter_leaves_the_others_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    before = _rows(settings, vol)
    with open_db(settings.db_path) as conn:
        second = repo.list_chapters(conn, vol)[1].id
        inside = {s.id for s in repo.list_segments(conn, volume_id=vol) if s.chapter_id == second}
        turns = _count(conn, "turns")
    services.reset(settings, ResetAsk(volume_ids=[vol], chapter_ids=[second]))
    assert _rows(settings, vol) == {i: t for i, t in before.items() if i not in inside}
    [card] = services.library(settings)
    assert (card.status, card.exported) == ("translating", True)  # the old file is still whole
    with open_db(settings.db_path) as conn:
        assert repo.phase1_done(conn, vol) and repo.bible_approved(conn, vol)
        assert 0 < _count(conn, "turns") < turns
        assert not export_current(conn, settings, vol)
    _mock, cached = _translate(settings, vol, monkeypatch)
    after = _rows(settings, vol)
    assert cached == 0 and set(after) == set(before)
    assert services.library(settings)[0].status == "translated"


def test_the_notebook_goes_for_every_volume_of_the_series(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, 1)
        bible.address_style = "classic"
        save_bible(conn, 1, bible)
        repo.note_bible_change(conn, vol, [bible.characters[0].id])
        assert repo.pending_bible_changes(conn, vol)
    texts = _rows(settings, vol)
    ask = ResetAsk(volume_ids=[vol], translations=False, notebook=True)
    preview = services.reset_preview(settings, ask)
    assert (preview.lines, preview.hand_edits) == (0, 0)
    [loss] = preview.notebooks
    assert (loss.characters, loss.volumes) == (len(bible.characters), 1) and loss.terms == 1

    done = services.reset(settings, ask)
    assert done.backup is not None
    with open_db(Path(done.backup)) as copy:
        assert load_bible(copy, 1).characters
    assert _rows(settings, vol) == texts  # the text is not the notebook's
    with open_db(settings.db_path) as conn:
        blank = load_bible(conn, 1)
        # How to translate is a setting the reader chose, not something that was read.
        assert (blank.characters, blank.glossary, blank.address_style) == ([], [], "classic")
        assert not repo.phase1_done(conn, vol) and not repo.bible_approved(conn, vol)
        assert repo.pending_bible_changes(conn, vol) == []
        assert _count(conn, "prescan") == 0
    assert services.library(settings)[0].status == "translated"
    run_mock_prescan(settings.db_path, vol, MockProvider(responder=translator_responder))
    with open_db(settings.db_path) as conn:
        assert load_bible(conn, 1).characters and repo.phase1_done(conn, vol)


def test_lines_that_once_failed_are_not_called_failed_after_a_reset(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, volume_id=vol)
        first, last = segs[0], segs[-1]
        for s in (first, last):
            repo.record_attempt(
                conn, segment_id=s.id, text="", origin="llm", model="m", cache_key=None,
                valid=False, error="too short",
            )  # fmt: skip
    services.reset(settings, ResetAsk(volume_ids=[vol], chapter_ids=[last.chapter_id]))
    with open_db(settings.db_path) as conn:
        assert repo.last_failures(conn, vol) == {}
    services.reset(settings, ResetAsk(volume_ids=[vol]))
    with open_db(settings.db_path) as conn:
        assert repo.last_failures(conn, vol) == {}
        repo.record_attempt(
            conn, segment_id=first.id, text="", origin="llm", model="m", cache_key=None,
            valid=False, error="again",
        )  # fmt: skip
        assert repo.last_failures(conn, vol) == {first.id: "again"}


def test_a_reset_is_refused_while_a_volume_it_touches_is_at_work(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    before = _rows(settings, vol)
    with volume_lock(settings, vol), pytest.raises(StoreError) as busy:
        services.reset(settings, ResetAsk(volume_ids=[vol]))
    assert (code_of(busy.value) or ("",))[0] == "volume_busy"
    assert _rows(settings, vol) == before


def test_what_does_not_exist_or_makes_no_sense_changes_nothing(tmp_path: Path) -> None:
    settings, vol, _hand = _library(tmp_path)
    before = _rows(settings, vol)
    for ask in (ResetAsk(volume_ids=[vol, 99]), ResetAsk(volume_ids=[vol], chapter_ids=[99])):
        with pytest.raises(NotFoundError):
            services.reset_preview(settings, ask)
        with pytest.raises(NotFoundError):
            services.reset(settings, ask)
    assert _rows(settings, vol) == before
    nonsense: tuple[dict[str, object], ...] = (
        {"volume_ids": []},
        {"volume_ids": [1, 2], "chapter_ids": [1]},
        {"volume_ids": [1], "chapter_ids": [1], "notebook": True},
        {"volume_ids": [1], "translations": False},
        {"volume_ids": [1], "translations": False, "notebook": True, "hand_edits": True},
    )
    for bad in nonsense:
        with pytest.raises(ValueError):
            ResetAsk.model_validate(bad)


@pytest.mark.parametrize("reimported", [False, True])
def test_the_next_run_never_gets_the_old_answers_from_the_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reimported: bool
) -> None:
    settings, vol, _hand = _library(tmp_path)

    def take_away(volume: int, *, by_reset: bool) -> None:
        with open_db(settings.db_path) as conn:
            chapters = [c.id for c in repo.list_chapters(conn, volume)]
            lines = [s.id for s in repo.list_segments(conn, volume_id=volume)]
            if not by_reset:
                repo.delete_scene_turns(
                    conn, [s.id for c in chapters for s in repo.list_scenes(conn, c)]
                )
                repo.clear_machine_translations(conn, segment_ids=lines)
                return
        services.reset(settings, ResetAsk(volume_ids=[volume], chapter_ids=chapters))

    take_away(vol, by_reset=True)
    _translate(settings, vol, monkeypatch)  # now the answers are cached under this run's keys
    if reimported:
        vol = services.reimport(settings, vol, force=True).volume_id
    else:
        take_away(vol, by_reset=False)
        mock, cached = _translate(settings, vol, monkeypatch)
        assert cached and not mock.calls  # what a reset has to prevent
    take_away(vol, by_reset=True)
    mock, cached = _translate(settings, vol, monkeypatch)
    assert mock.calls and cached == 0


def test_a_deleted_hand_edit_is_forgotten_where_the_volume_was_before_a_reimport(
    tmp_path: Path,
) -> None:
    settings, vol, _hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        home = repo.get_volume(conn, vol)
    away = services.Place(volume_id=vol, series_id=None, ordinal=1)
    services.arrange_volumes(
        settings, services.Arrangement(volumes=[away], new_series="Paper Moons")
    )
    new = services.reimport(settings, vol, force=True).volume_id
    assert services.reset(settings, ResetAsk(volume_ids=[new], hand_edits=True)).hand_edits == 1
    back = services.Place(volume_id=new, series_id=home.series_id, ordinal=home.ordinal)
    services.arrange_volumes(settings, services.Arrangement(volumes=[back]))
    with open_db(settings.db_path) as conn:
        assert repo.apply_overrides(conn, volume_id=new) == 0


def test_moving_a_volume_back_does_not_undo_its_reset(tmp_path: Path) -> None:
    settings, vol, hand = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        home = repo.get_volume(conn, vol)
        assert repo.phase1_done(conn, vol) and repo.bible_approved(conn, vol)
    away = services.Place(volume_id=vol, series_id=None, ordinal=1)
    moved = services.arrange_volumes(
        settings, services.Arrangement(volumes=[away], new_series="Paper Moons")
    )
    services.reset(settings, ResetAsk(volume_ids=[vol], hand_edits=True))
    services.arrange_volumes(settings, services.Arrangement(volumes=moved.before))
    with open_db(settings.db_path) as conn:
        assert repo.get_volume(conn, vol).series_id == home.series_id
        # Reading it ahead again asks for a new approval by itself.
        assert not repo.phase1_done(conn, vol)
        assert repo.apply_overrides(conn, volume_id=vol) == 0
        assert repo.get_translations(conn, [hand]) == {}


def test_an_edit_saved_while_the_backup_is_written_is_not_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, hand = _library(tmp_path)
    other = next(i for i in _rows(settings, vol) if i != hand)
    refused: list[bool] = []

    def slow(conn: sqlite3.Connection, dest: Path) -> Path:
        made = backup_db(conn, dest)
        with open_db(settings.db_path) as editor:
            editor.execute("PRAGMA busy_timeout = 50")
            try:
                repo.set_human_translation(editor, segment_id=other, text="Sửa đúng lúc đó.")
            except sqlite3.OperationalError:
                refused.append(True)
        return made

    monkeypatch.setattr(resets, "backup_db", slow)
    done = services.reset(settings, ResetAsk(volume_ids=[vol], hand_edits=True))
    assert refused == [True] and done.hand_edits == 1


def test_a_finished_start_over_does_not_answer_for_lines_reset_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, _hand = _library(tmp_path)
    services.start_over(settings, vol)
    # Stopped before the first line: the same command goes on, whatever was reset meanwhile.
    with open_db(settings.db_path) as conn:
        chapter = repo.list_chapters(conn, vol)[1].id
    ask = ResetAsk(volume_ids=[vol], chapter_ids=[chapter])
    services.reset(settings, ask)
    assert services.unfinished_start_over(settings, vol)
    _translate(settings, vol, monkeypatch)
    services.start_over(settings, vol)
    _translate(settings, vol, monkeypatch)
    assert services.unfinished_start_over(settings, vol) is None
    services.reset(settings, ask)
    assert services.unfinished_start_over(settings, vol) is None  # asked anew, not carried on


def test_a_stopped_start_over_goes_on_after_what_was_left_of_it_is_reset(tmp_path: Path) -> None:
    """Or the chapters it had finished would be paid for once more."""
    settings, vol, _hand = _library(tmp_path)
    services.start_over(settings, vol)
    with open_db(settings.db_path) as conn:
        first, *rest = [c.id for c in repo.list_chapters(conn, vol)]
        lines = [s for s in repo.list_segments(conn, volume_id=vol) if s.chapter_id == first]
        conn.execute("UPDATE translation SET flag = NULL")
        repo.flag_restart(
            conn,
            segment_ids=[
                s.id for s in repo.list_segments(conn, volume_id=vol) if s.chapter_id in rest
            ],
        )
    services.reset(settings, ResetAsk(volume_ids=[vol], chapter_ids=rest))
    left = services.unfinished_start_over(settings, vol)
    assert left
    new = services.reimport(settings, vol, force=True).volume_id
    assert services.unfinished_start_over(settings, new) == left
    assert set(_rows(settings, new)) and len(_rows(settings, new)) == len(lines)


def test_nothing_of_the_old_text_is_offered_or_reported_after_a_reset(tmp_path: Path) -> None:
    settings, vol, hand = _library(tmp_path)
    fix = {"segment_id": hand, "reason": "old", "round": 1}
    with open_db(settings.db_path) as conn:
        who = load_bible(conn, 1).characters[0].id
        job = repo.start_job(conn, volume_id=vol, kind="translate")
        repo.note_bible_change(conn, vol, [who])  # changed while it ran: counts whatever the text
        repo.update_job(conn, job, status="done")
        repo.add_event(conn, volume_id=vol, kind=AUTO_FIX_EVENT, payload=fix)
        assert repo.pending_bible_changes(conn, vol) == [who]
    services.reset(settings, ResetAsk(volume_ids=[vol]))
    with open_db(settings.db_path) as conn:
        assert repo.pending_bible_changes(conn, vol) == []
        repo.add_event(conn, volume_id=vol, kind=AUTO_FIX_EVENT, payload={**fix, "reason": "new"})
    view = services.last_review_report(settings, vol)
    assert [a.reason for a in view.actions] == ["new"]
