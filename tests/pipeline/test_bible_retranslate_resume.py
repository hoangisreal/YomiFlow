"""A stopped "retranslate the affected scenes" goes on where it stopped, and says what is old."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from support.pipeline import make_runner, make_translator, run_mock_prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.engines.translate.dryrun import echo_reply
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import RefusalError
from yomiflow.infra.llm.mock import EchoProvider, MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo

EVERYONE = {"rin", "tomo"}


def _change(conn: sqlite3.Connection, term: str) -> None:
    bible = load_bible(conn, 1)
    bible.edges[0].self_term = term
    save_bible(conn, 1, bible)


def _volume(tmp_path: Path) -> tuple[Path, sqlite3.Connection, int, int]:
    """A translated volume whose notebook then changed; also how many scenes that affects."""
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_mock_prescan(db, vol, mock)
    make_translator(db, mock).translate_volume(vol)
    probe_db, probe_conn, probe_vol = fixture_volume(tmp_path / "probe")
    run_mock_prescan(probe_db, probe_vol, MockProvider(responder=translator_responder))
    probe = MockProvider(responder=translator_responder)
    make_translator(probe_db, probe).translate_volume(probe_vol)
    probe_conn.close()
    affected = make_translator(probe_db, probe).retranslate_for_bible(probe_vol, EVERYONE).scenes
    assert affected >= 2
    _change(conn, "mình")
    return db, conn, vol, affected


def _new(request: LLMRequest) -> str:
    return translator_responder(request).replace("VI·", "MỚI·")


def _stop_after(db: Path, vol: int, scenes: int) -> int:
    """Run the retranslation and press Stop once ``scenes`` are done; returns the paid calls."""
    cancel = threading.Event()
    mock = MockProvider(responder=_new)
    done = 0

    def progress(_frac: float, _msg: str) -> None:
        nonlocal done
        done += 1
        if done >= scenes:
            cancel.set()

    t = Translator(
        db, runner=make_runner(mock), model="mock-model", concurrency=1, progress=progress,
        cancel=cancel,
    )  # fmt: skip
    with pytest.raises(Cancelled):
        t.retranslate_for_bible(vol, EVERYONE)
    return len(mock.calls)


def _flags(conn: sqlite3.Connection, vol: int) -> dict[int, repo.TranslationRow]:
    return repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])


def test_a_stopped_retranslation_pays_only_for_the_scenes_left(tmp_path: Path) -> None:
    db, conn, vol, affected = _volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    locked = segs[-1]
    repo.set_human_translation(conn, segment_id=locked.id, text="Bản sửa tay.")
    paid = _stop_after(db, vol, affected - 1)

    rows = _flags(conn, vol)
    stale = {i for i, t in rows.items() if t.flag == "stale"}
    assert stale and all(rows[i].text.startswith(("VI·", "<", "“")) for i in stale)
    assert not any("MỚI·" in rows[i].text for i in stale)  # the old text, marked as old
    assert repo.count_stale(conn, vol) == len(stale)  # so the app asks before exporting it
    assert rows[locked.id].human_locked and rows[locked.id].flag is None

    rest = MockProvider(responder=_new)
    stats = make_translator(db, rest).retranslate_for_bible(vol, EVERYONE)
    assert paid + len(rest.calls) == affected and stats.scenes == 1
    assert repo.count_stale(conn, vol) == 0
    assert _flags(conn, vol)[locked.id].text == "Bản sửa tay."

    # That change is done: asking again is a new wish and redoes every scene.
    assert make_translator(db, rest).retranslate_for_bible(vol, EVERYONE).scenes == affected


def test_another_notebook_change_redoes_the_scenes_already_done(tmp_path: Path) -> None:
    db, conn, vol, affected = _volume(tmp_path)
    _stop_after(db, vol, 1)
    _change(conn, "em")
    stats = make_translator(db, MockProvider(responder=_new)).retranslate_for_bible(vol, EVERYONE)
    assert stats.scenes == affected


def test_a_line_rewritten_after_the_stop_does_not_hide_its_scene(tmp_path: Path) -> None:
    # Refine or a pronoun fix writes a fresh row without the flag; the scene is still not redone.
    db, conn, vol, affected = _volume(tmp_path)
    paid = _stop_after(db, vol, affected - 1)
    for sid, tr in _flags(conn, vol).items():
        if tr.flag == "stale":
            repo.write_machine_translation(
                conn, segment_id=sid, text=tr.text, origin="llm", model="m", cache_key=None
            )
    mock = MockProvider(responder=_new)
    make_translator(db, mock).retranslate_for_bible(vol, EVERYONE)
    assert len(mock.calls) == affected - paid


def test_refused_scenes_are_the_only_ones_a_rerun_asks(tmp_path: Path) -> None:
    db, conn, vol, affected = _volume(tmp_path)

    asked: list[LLMRequest] = []

    def one_refusal(request: LLMRequest) -> str:
        asked.append(request)
        if len(asked) == 1:
            raise RefusalError("no")
        return _new(request)

    make_translator(db, MockProvider(responder=one_refusal)).retranslate_for_bible(vol, EVERYONE)
    assert repo.count_stale(conn, vol) > 0
    mock = MockProvider(responder=_new)
    assert make_translator(db, mock).retranslate_for_bible(vol, EVERYONE).scenes == 1 < affected


def test_a_dry_run_marks_nothing_as_old(tmp_path: Path) -> None:
    db, conn, vol, affected = _volume(tmp_path)
    dry = Translator(db, runner=LLMRunner(EchoProvider(echo_reply)), model=repo.DRY_RUN_MODEL)
    dry.retranslate_for_bible(vol, EVERYONE)
    assert repo.count_stale(conn, vol) == 0
    mock = MockProvider(responder=_new)
    assert make_translator(db, mock).retranslate_for_bible(vol, EVERYONE).scenes == affected


def test_a_plain_translate_leaves_the_marked_lines_alone(tmp_path: Path) -> None:
    db, conn, vol, _affected = _volume(tmp_path)
    _stop_after(db, vol, 1)
    before = _flags(conn, vol)
    mock = MockProvider(responder=_new)
    make_translator(db, mock).translate_volume(vol)
    assert mock.calls == [] and _flags(conn, vol) == before


def test_a_stop_during_the_last_scene_leaves_nothing_to_pay_again(tmp_path: Path) -> None:
    # The scene in flight is finished after Stop: every scene is new, the job still "cancelled",
    # so the app keeps offering the same request. Accepting it must not pay for the scenes twice.
    db, conn, vol, affected = _volume(tmp_path)
    assert _stop_after(db, vol, affected) >= affected
    assert repo.count_stale(conn, vol) == 0

    mock = MockProvider(responder=_new)
    assert make_translator(db, mock).retranslate_for_bible(vol, EVERYONE).scenes == 0
    assert mock.calls == []

    # That request is closed now: the next one is a new wish.
    assert make_translator(db, mock).retranslate_for_bible(vol, EVERYONE).scenes == affected
