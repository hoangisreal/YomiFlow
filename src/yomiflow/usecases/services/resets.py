"""Taking volumes, chapters or a series' notebook back to how they were after the import.

Nothing is translated and no model is called. Hand edits stay unless the reader asks for them to
go as well (ADR-0007); before anything a reader made is removed, the database is backed up.
"""

from __future__ import annotations

import contextlib
import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import backup_db, open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.locks import volume_lock

logger = logging.getLogger(__name__)


class ResetAsk(BaseModel):
    """What to take back. ``notebook`` is about the whole series of each volume."""

    volume_ids: list[int] = Field(min_length=1, max_length=1000)
    chapter_ids: list[int] | None = Field(default=None, min_length=1, max_length=5000)
    translations: bool = True
    notebook: bool = False
    hand_edits: bool = False  # remove the reader's own lines too
    # How many of them the question named; refused when there are more by now.
    hand_edits_seen: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _makes_sense(self) -> ResetAsk:
        if self.chapter_ids is not None and (len(self.volume_ids) != 1 or self.notebook):
            raise ValueError("chapters are reset in one volume, without the notebook")
        if self.hand_edits and not self.translations:
            raise ValueError("hand edits go only with the translations around them")
        if not (self.translations or self.notebook):
            raise ValueError("nothing to reset")
        return self


class NotebookLoss(BaseModel):
    series_id: int
    series_name: str
    characters: int
    pairs: int  # address terms
    terms: int
    volumes: int  # volumes on the shelf that will be read ahead again


class ResetPreview(BaseModel):
    lines: int  # machine lines that go
    hand_edits: int  # the reader's own lines among them, which stay unless asked
    notebooks: list[NotebookLoss]
    spent_usd: float  # already spent on these volumes; still counts towards their budgets


class ResetDone(BaseModel):
    lines: int
    hand_edits: int  # removed ones
    backup: str | None  # a copy of the database from before, when something hand-made went


def reset_preview(settings: Settings, ask: ResetAsk) -> ResetPreview:
    """What :func:`reset` would take away."""
    with open_db(settings.db_path) as conn:
        counts = [repo.count_lines(conn, segment_ids=_lines_of(conn, v, ask)) for v in _ids(ask)]
        return ResetPreview(
            lines=sum(c[0] for c in counts) if ask.translations else 0,
            hand_edits=sum(c[1] for c in counts) if ask.translations else 0,
            notebooks=[_loss(conn, sid) for sid in _series_of(conn, ask)],
            spent_usd=sum(repo.volume_cost(conn, v).cost_usd for v in _ids(ask)),
        )


def reset_volumes(settings: Settings, ask: ResetAsk) -> list[int]:
    """Every active volume this touches; none of them may be at work."""
    with open_db(settings.db_path) as conn:
        found = set(_ids(ask))
        for vid in found:
            repo.require_active(conn, vid)
        for sid in _series_of(conn, ask):
            found |= {v.id for v in repo.list_volumes(conn, series_id=sid)}
        return sorted(found)


def reset(settings: Settings, ask: ResetAsk) -> ResetDone:
    """Take it back, all or nothing. What was spent, exported files, the history of every line
    and an added reference translation stay."""
    with contextlib.ExitStack() as held:
        for vid in reset_volumes(settings, ask):
            held.enter_context(volume_lock(settings, vid))
        with open_db(settings.db_path) as conn, transaction(conn):
            _refuse_unseen(conn, ask)
            # Copied while nobody else can write: an edit saved meanwhile would be lost.
            backup = _backup(settings) if _hand_made(conn, ask) else None
            lines = removed = 0
            for vid in _ids(ask) if ask.translations else []:
                machine, hand = _reset_text(conn, vid, ask)
                lines, removed = lines + machine, removed + hand
            for sid in _series_of(conn, ask):
                _reset_notebook(conn, sid)
    logger.info(
        "đặt lại %d tập: gỡ %d đoạn dịch máy, %d đoạn sửa tay; sổ tay: %s",
        len(_ids(ask)), lines, removed, ask.notebook,
    )  # fmt: skip
    return ResetDone(
        lines=lines, hand_edits=removed, backup=None if backup is None else str(backup)
    )


def _refuse_unseen(conn: sqlite3.Connection, ask: ResetAsk) -> None:
    """An edit saved in another window while the question was open was never agreed to go."""
    if not ask.hand_edits or ask.hand_edits_seen is None:
        return
    now = sum(repo.count_lines(conn, segment_ids=_lines_of(conn, v, ask))[1] for v in _ids(ask))
    if now > ask.hand_edits_seen:
        raise coded(
            StoreError(f"vừa có thêm câu sửa tay (giờ là {now}); chưa gỡ gì, hãy xem lại"),
            "reset_changed",
            n=now,
        )


def _ids(ask: ResetAsk) -> list[int]:
    return list(dict.fromkeys(ask.volume_ids))


def _series_of(conn: sqlite3.Connection, ask: ResetAsk) -> list[int]:
    """The series whose notebook goes."""
    if not ask.notebook:
        return []
    return sorted({repo.get_volume(conn, vid).series_id for vid in _ids(ask)})


def _lines_of(conn: sqlite3.Connection, volume_id: int, ask: ResetAsk) -> list[int]:
    repo.get_volume(conn, volume_id)
    if ask.chapter_ids is not None:
        known = {c.id for c in repo.list_chapters(conn, volume_id)}
        if missing := [c for c in ask.chapter_ids if c not in known]:
            raise NotFoundError(f"chương {missing[0]} của tập {volume_id}")
    wanted = None if ask.chapter_ids is None else set(ask.chapter_ids)
    return [
        s.id
        for s in repo.list_segments(conn, volume_id=volume_id)
        if wanted is None or s.chapter_id in wanted
    ]


def _loss(conn: sqlite3.Connection, series_id: int) -> NotebookLoss:
    bible = load_bible(conn, series_id)
    return NotebookLoss(
        series_id=series_id,
        series_name=repo.get_series(conn, series_id).name,
        characters=len(bible.characters),
        pairs=len(bible.edges),
        terms=len(bible.glossary),
        volumes=len(repo.list_volumes(conn, series_id=series_id)),
    )


def _hand_made(conn: sqlite3.Connection, ask: ResetAsk) -> bool:
    """Whether something goes that no model could write again."""
    if any(load_bible(conn, sid) != _blank(conn, sid) for sid in _series_of(conn, ask)):
        return True
    return ask.hand_edits and any(
        repo.count_lines(conn, segment_ids=_lines_of(conn, vid, ask))[1] for vid in _ids(ask)
    )


def _backup(settings: Settings) -> Path:
    at = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    # A second connection: SQLite does not copy from the one that holds the write lock.
    with open_db(settings.db_path) as reader:
        return backup_db(reader, settings.data_dir / "backups" / f"before-reset-{at}.db")


def _reset_text(conn: sqlite3.Connection, volume_id: int, ask: ResetAsk) -> tuple[int, int]:
    lines = _lines_of(conn, volume_id, ask)
    whole = ask.chapter_ids is None
    chapters = [
        c.id
        for c in repo.list_chapters(conn, volume_id)
        if ask.chapter_ids is None or c.id in ask.chapter_ids
    ]
    unfinished = _starting_over(conn, volume_id)
    # Cached answers go with the text, or the next run would write the same lines back for free.
    repo.cache_forget(conn, segment_ids=lines)
    repo.delete_scene_turns(conn, [s.id for c in chapters for s in repo.list_scenes(conn, c)])
    hand = repo.remove_hand_edits(conn, segment_ids=lines) if ask.hand_edits else 0
    machine = repo.clear_machine_translations(conn, segment_ids=lines)
    repo.clear_qa_issues(conn, volume_id=volume_id, segment_ids=lines, whole=whole)
    gone = {"lines": machine, "hand_edits": hand, "unfinished": unfinished}
    if whole:
        _forget_reading(conn, volume_id)
        _close_changes(conn, volume_id)
        repo.set_volume_status(conn, volume_id, "imported")
        repo.add_event(conn, volume_id=volume_id, kind=repo.VOLUME_RESET, payload=gone)
    else:
        if machine + hand and repo.get_volume(conn, volume_id).status == "translated":
            repo.set_volume_status(conn, volume_id, "translating")
        payload = {**gone, "chapters": chapters}
        repo.add_event(conn, volume_id=volume_id, kind=repo.CHAPTERS_RESET, payload=payload)
    return machine, hand


def _starting_over(conn: sqlite3.Connection, volume_id: int) -> bool:
    """Whether a start-over still has lines to do: the same request then goes on after the reset,
    instead of marking what it already paid for again."""
    asked = repo.open_start_over(conn, volume_id)
    if asked is None:
        return False
    numbers = asked.payload.get("chapters")  # None: all of them
    chapters = {
        c.id for c in repo.list_chapters(conn, volume_id) if numbers is None or c.ordinal in numbers
    }
    lines = [
        s.id for s in repo.list_segments(conn, volume_id=volume_id) if s.chapter_id in chapters
    ]
    return len(repo.settled(repo.get_translations(conn, lines))) < len(lines)


def _forget_reading(conn: sqlite3.Connection, volume_id: int) -> None:
    """The volume was never read ahead: neither its chapters nor its part of the notebook."""
    repo.clear_prescan(conn, volume_id=volume_id)
    if repo.phase1_done(conn, volume_id):
        repo.add_event(conn, volume_id=volume_id, kind=repo.PRESCAN_RESTART, payload={})
    if repo.get_volume(conn, volume_id).status == "prescanned":
        repo.set_volume_status(conn, volume_id, "imported")


def _close_changes(conn: sqlite3.Connection, volume_id: int) -> None:
    """No scene waits any more to be translated again after a change of the notebook."""
    upto = repo.last_event_id(conn)
    if waiting := repo.pending_bible_changes(conn, volume_id):
        repo.close_bible_changes(conn, volume_id, waiting, upto=upto)


def _reset_notebook(conn: sqlite3.Connection, series_id: int) -> None:
    old = load_bible(conn, series_id)
    if old != _blank(conn, series_id):
        repo.save_snapshot(
            conn, series_id=series_id, digest=old.digest(), data=old.canonical_json()
        )
    # How the series is to be translated is the reader's choice, not something that was read.
    blank = _blank(conn, series_id).model_copy(
        update={"address_style": old.address_style, "translator_notes": old.translator_notes}
    )
    if blank == _blank(conn, series_id):
        repo.delete_bible(conn, series_id)
    else:
        save_bible(conn, series_id, blank)
    # Volumes that left the series cannot come back to entries that are gone (ADR-0028).
    repo.note_number_taken(conn, series_id=series_id, ordinal=None)
    for vol in repo.list_volumes(conn, series_id=series_id, archived=True):
        _forget_reading(conn, vol.id)
        if repo.bible_approved(conn, vol.id):
            repo.add_event(conn, volume_id=vol.id, kind="bible.review_needed", payload={})
        _close_changes(conn, vol.id)
        repo.add_event(conn, volume_id=vol.id, kind=repo.NOTEBOOK_RESET, payload={})


def _blank(conn: sqlite3.Connection, series_id: int) -> Bible:
    return Bible(series=repo.get_series(conn, series_id).name)
