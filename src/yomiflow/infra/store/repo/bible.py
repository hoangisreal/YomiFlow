"""The series notebook as stored: JSON, snapshots, approval, changes waiting for a redo."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from yomiflow.infra.store.repo.events import (
    CHAPTERS_RESET,
    VOLUME_RESET,
    add_event,
    latest_event,
    latest_event_row,
    newest_event_id,
)
from yomiflow.infra.store.repo.rows import EventRow, one_row


# ------------------------------------------------------------------ bible JSON + snapshots
def load_bible_json(conn: sqlite3.Connection, series_id: int) -> str | None:
    row = conn.execute("SELECT data FROM bible WHERE series_id = ?", (series_id,)).fetchone()
    return str(row["data"]) if row is not None else None


def save_bible_json(conn: sqlite3.Connection, series_id: int, data: str) -> None:
    conn.execute(
        "INSERT INTO bible (series_id, data) VALUES (?, ?) ON CONFLICT (series_id) DO UPDATE "
        "SET data = excluded.data, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
        (series_id, data),
    )


def delete_bible(conn: sqlite3.Connection, series_id: int) -> None:
    """Take a series' notebook away; frozen snapshots of it stay."""
    conn.execute("DELETE FROM bible WHERE series_id = ?", (series_id,))


def save_snapshot(conn: sqlite3.Connection, *, series_id: int, digest: str, data: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO bible_snapshot (hash, series_id, data) VALUES (?, ?, ?)",
        (digest, series_id, data),
    )


def load_snapshot(conn: sqlite3.Connection, digest: str) -> str:
    row = conn.execute("SELECT data FROM bible_snapshot WHERE hash = ?", (digest,)).fetchone()
    return str(one_row(row, f"bản lưu sổ tay {digest}")["data"])


def approve_bible(conn: sqlite3.Connection, volume_id: int) -> bool:
    """Record that the bible of this volume was reviewed; False if it already was approved.

    Approval is an event newer than the volume's latest Phase 1 run, so rerunning Phase 1
    (which changes the bible) withdraws it.
    """
    if bible_approved(conn, volume_id):
        return False
    add_event(conn, volume_id=volume_id, kind="bible.approved", payload={})
    return True


# Events after which the notebook holds new entries nobody reviewed: Phase 1, and learning
# from the user's reference translation when it added or changed something (ADR-0017).
REVIEW_EVENTS = ("prescan.done", "bible.review_needed")


def bible_approved(conn: sqlite3.Connection, volume_id: int) -> bool:
    approved = newest_event_id(conn, volume_id, "bible.approved")
    changed = max(newest_event_id(conn, volume_id, kind) for kind in REVIEW_EVENTS)
    return approved > 0 and approved > changed


# A notebook change waits, per volume, for its scenes to be redone. Kept as events so the offer
# outlives the page and the app; a volume's own rows, since each volume is redone by itself.
BIBLE_CHANGED = "bible.changed"  # {"characters", "running", "narrated": see note_bible_change}
BIBLE_REDONE = "bible.redone"  # {"characters": ids, "upto": last event id it covers}
_READ_AHEAD_FIRST = ("pipeline", "sample", "series-queue")  # jobs that start with Phase 1


def job_holds_old_notebook(conn: sqlite3.Connection, volume_id: int) -> bool:
    """Whether a running job may go on writing from the notebook as it was before a change."""
    row = conn.execute(
        "SELECT kind FROM job WHERE volume_id = ? AND status = 'running' LIMIT 1", (volume_id,)
    ).fetchone()
    # A job that is still reading ahead opens the notebook for translating only afterwards.
    reading = row is not None and (
        row["kind"] == "prescan"
        or (row["kind"] in _READ_AHEAD_FIRST and not phase1_done(conn, volume_id))
    )
    return row is not None and not reading


def note_bible_change(
    conn: sqlite3.Connection,
    volume_id: int,
    characters: Sequence[str],
    *,
    narrated: Mapping[str, Collection[int]] | None = None,
) -> None:
    """Remember characters whose scenes no longer match the notebook, and whether a job that may
    hold the old notebook is writing (``running``). ``narrated``: chapters (by number) they told
    until this change, which the notebook does not lead to any more."""
    if not characters:
        return
    payload: dict[str, object] = {
        "characters": list(characters),
        "running": job_holds_old_notebook(conn, volume_id),
    }
    if narrated:
        payload["narrated"] = {who: sorted(chapters) for who, chapters in narrated.items()}
    add_event(conn, volume_id=volume_id, kind=BIBLE_CHANGED, payload=payload)


def close_bible_changes(
    conn: sqlite3.Connection, volume_id: int, characters: Iterable[str], *, upto: int
) -> None:
    """These characters' changes up to event ``upto`` are dealt with (redone or dismissed); a
    change made later, while the job ran, stays pending."""
    add_event(
        conn,
        volume_id=volume_id,
        kind=BIBLE_REDONE,
        payload={"characters": sorted(characters), "upto": upto},
    )


def pending_bible_changes(conn: sqlite3.Connection, volume_id: int) -> list[str]:
    """Characters changed in the notebook whose scenes still wait to be translated again.

    A change counts only while the volume holds machine text at least as old as it: text
    translated afterwards already used the new entry. A job at work during the change had read
    the old notebook, so its later rows prove nothing.
    """
    oldest = conn.execute(
        "SELECT MIN(t.updated_at) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.human_locked = 0",
        (volume_id,),
    ).fetchone()[0]
    rows, redone = _bible_changes(conn, volume_id)
    changed: dict[str, int] = {}
    for row in rows:
        payload = json.loads(row["payload"])
        if payload["running"] or (oldest is not None and oldest <= row["created_at"]):
            changed.update(dict.fromkeys(payload["characters"], int(row["id"])))
    return sorted(cid for cid, at in changed.items() if at > redone.get(cid, 0))


def narrated_before(conn: sqlite3.Connection, volume_id: int) -> dict[str, set[int]]:
    """Chapters (by number) each character told until a change that still waits."""
    rows, redone = _bible_changes(conn, volume_id)
    told: dict[str, set[int]] = {}
    for row in rows:
        for cid, chapters in json.loads(row["payload"]).get("narrated", {}).items():
            if int(row["id"]) > redone.get(cid, 0):
                told.setdefault(cid, set()).update(chapters)
    return told


def _bible_changes(
    conn: sqlite3.Connection, volume_id: int
) -> tuple[list[sqlite3.Row], dict[str, int]]:
    """The volume's changes, and up to which event each character's are dealt with."""
    rows = conn.execute(
        "SELECT id, kind, payload, created_at FROM event "
        "WHERE volume_id = ? AND kind IN (?, ?) ORDER BY id",
        (volume_id, BIBLE_CHANGED, BIBLE_REDONE),
    ).fetchall()
    redone: dict[str, int] = {}
    for row in rows:
        if row["kind"] == BIBLE_REDONE:
            payload = json.loads(row["payload"])
            for cid in payload["characters"]:
                redone[cid] = max(redone.get(cid, 0), int(payload["upto"]))
    return [row for row in rows if row["kind"] == BIBLE_CHANGED], redone


PRESCAN_RESTART = "prescan.restart"  # the reader asked to read the volume ahead again
START_OVER_EVENT = "translate.start_over"


def open_start_over(conn: sqlite3.Connection, volume_id: int) -> EventRow | None:
    """The latest start-over, unless a reset came after its last line: what is missing then was
    taken away on purpose. Each reset records whether one was still going on (``unfinished``)."""
    last = latest_event_row(conn, volume_id=volume_id, kind=START_OVER_EVENT)
    if last is None:
        return None
    kinds = (VOLUME_RESET, CHAPTERS_RESET)
    found = [latest_event_row(conn, volume_id=volume_id, kind=kind) for kind in kinds]
    since = [e for e in found if e is not None and e.id > last.id]
    if since and not max(since, key=lambda e: e.id).payload.get("unfinished"):
        return None
    return last


def phase1_done(conn: sqlite3.Connection, volume_id: int) -> bool:
    return newest_event_id(conn, volume_id, "prescan.done") > newest_event_id(
        conn, volume_id, PRESCAN_RESTART
    )


def prescan_done(
    conn: sqlite3.Connection, volume_id: int, *, dry_run: bool
) -> dict[str, Any] | None:
    """The latest Phase 1 result; one a --dry-run wrote does not count for a real run, nor one
    from before the reader asked to read the volume again."""
    if not phase1_done(conn, volume_id):
        return None
    done = latest_event(conn, volume_id=volume_id, kind="prescan.done")
    if done is not None and done.get("dry_run") and not dry_run:
        return None
    return done
