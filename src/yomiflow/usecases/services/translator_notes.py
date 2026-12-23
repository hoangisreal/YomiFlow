"""Translator's notes: the series switch and the note of one line (ADR-0019)."""

from __future__ import annotations

import sqlite3

from pydantic import BaseModel

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.engines.lines import (
    TN_MAX_CHARS,
    clean_note_text,
    note_has_placeholder,
    translator_note_of,
    with_translator_note,
)
from yomiflow.engines.qa.checks import run_qa
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.notebook import BibleConflictError
from yomiflow.usecases.services.segments import SegmentView, _one_view


class TranslatorNotesSaved(BaseModel):
    revision: str
    translator_notes: bool


def set_translator_notes(
    settings: Settings, volume_id: int, enabled: bool, *, revision: str | None
) -> TranslatorNotesSaved:
    """Turn translator's notes on or off for the series (ADR-0019).

    Only what is translated from now on changes: lines already translated keep their text and
    notes (re-translate scenes to get notes there). Off also leaves notes out of the export.
    """
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            if old.translator_notes != enabled:
                save_bible(
                    conn, vol.series_id, old.model_copy(update={"translator_notes": enabled})
                )
            saved = load_bible(conn, vol.series_id)
    return TranslatorNotesSaved(revision=saved.digest(), translator_notes=saved.translator_notes)


def count_translator_notes(settings: Settings, volume_id: int) -> int:
    """Lines of a volume that carry a translator's note."""
    with open_db(settings.db_path) as conn:
        return len(_noted_segments(conn, volume_id))


def _noted_segments(conn: sqlite3.Connection, volume_id: int) -> list[int]:
    segs = repo.list_segments(conn, volume_id=volume_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    return [sid for sid, t in trs.items() if translator_note_of(t.notes) is not None]


def set_translator_note(settings: Settings, segment_id: int, text: str | None) -> SegmentView:
    """Write, change or (empty text) delete a line's translator's note by hand.

    The line is not locked: a note is not a hand edit of the text. A later machine run of an
    unlocked line may replace the note with its own; a locked line keeps it (ADR-0019).
    """
    if note_has_placeholder(text or ""):
        raise coded(
            ValueError("chú thích không được chứa thẻ định dạng như <t1>"),
            "translator_note_placeholder",
        )
    clean = clean_note_text(text or "")
    if len(clean) > TN_MAX_CHARS:
        raise coded(
            ValueError(f"chú thích quá dài (tối đa {TN_MAX_CHARS} ký tự)"),
            "translator_note_too_long",
            max=TN_MAX_CHARS,
        )
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        # Read and write in one transaction: a run writing this line meanwhile must not have its
        # utterance notes replaced by the ones read before it.
        with transaction(conn):
            repo.require_active(conn, seg.volume_id)
            tr = repo.get_translations(conn, [seg.id]).get(seg.id)
            if tr is None:
                raise coded(
                    ValueError("đoạn này chưa có bản dịch; dịch xong mới thêm được chú thích"),
                    "translator_note_untranslated",
                )
            repo.set_translation_notes(
                conn, segment_id=seg.id, notes=with_translator_note(tr.notes, seg.ordinal, clean)
            )
            # Duplicate notes are judged across the volume: recheck every noted line, not
            # only this one, so a removed duplicate clears its twin's finding too.
            noted = {seg.id, *_noted_segments(conn, seg.volume_id)}
            run_qa(conn, seg.volume_id, segment_ids=sorted(noted))
        return _one_view(conn, seg)
