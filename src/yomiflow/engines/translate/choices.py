"""What the reader did with the findings of a whole read (ADR-0023): suggestions taken all at
once, which can be undone, and false alarms dismissed. All of it is ``event`` rows."""

from __future__ import annotations

import sqlite3

from pydantic import BaseModel

from yomiflow.engines.translate.reading import ReadResult
from yomiflow.engines.translate.state import BIBLE_REDO_EVENT
from yomiflow.infra.store import repo

APPLIED_EVENT = "review.applied"
UNDONE_EVENT = "review.undone"
DISMISSED_EVENT = "review.dismissed"


class AppliedLine(BaseModel):
    before: repo.TranslationRow
    written: repo.TranslationRow
    override: str | None = None  # the series' hand edit for this source before the apply


class AppliedBatch(BaseModel):
    """What one "apply all" wrote, stored so that it can be undone."""

    batch_id: str
    lines: list[AppliedLine]


class UndoableBatch(BaseModel):
    batch_id: str
    lines: int  # still as the batch wrote them


def undoable_batch(conn: sqlite3.Connection, volume_id: int) -> tuple[AppliedBatch, int] | None:
    """The newest "apply all" not undone that still has lines as it wrote them, and how many.

    A reset, start-over or notebook redo since ends it: they pass over hand edits, so a line given
    back afterwards would keep the old text for good."""
    reset = max(
        repo.newest_event_id(conn, volume_id, kind)
        for kind in (
            repo.VOLUME_RESET,
            repo.CHAPTERS_RESET,
            repo.START_OVER_EVENT,
            BIBLE_REDO_EVENT,
        )
    )
    undone = {e["batch_id"] for e in repo.list_events(conn, volume_id=volume_id, kind=UNDONE_EVENT)}
    applied = repo.list_events(conn, volume_id=volume_id, kind=APPLIED_EVENT, after_id=reset)
    for payload in reversed(applied):
        if payload["batch_id"] in undone:
            continue
        batch = AppliedBatch.model_validate(payload)
        trs = repo.get_translations(conn, [x.written.segment_id for x in batch.lines])
        left = sum(repo.as_written(trs.get(x.written.segment_id), x.written) for x in batch.lines)
        if left:
            return batch, left
    return None


def without_dismissed(
    conn: sqlite3.Connection, volume_id: int, read: ReadResult, reset: int
) -> ReadResult:
    """A dismissal is about the line as it was read, so another review does not bring it back."""
    said = {
        (e["segment_id"], e["kind"], e["line_hash"]): e["dismissed"]
        for e in repo.list_events(conn, volume_id=volume_id, kind=DISMISSED_EVENT, after_id=reset)
    }
    kept = [f for f in read.findings if not said.get((f.segment_id, f.kind, f.line_hash))]
    return read.model_copy(update={"findings": kept, "dismissed": len(read.findings) - len(kept)})
