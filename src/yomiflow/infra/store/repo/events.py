"""The event log of a volume or series, and the small states kept in it."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.repo.rows import EventRow, nfc, one_row


def add_event(
    conn: sqlite3.Connection, *, volume_id: int | None, kind: str, payload: dict[str, Any]
) -> int:
    """Append an event; returns its id (a later event can point back to it)."""
    cur = conn.execute(
        "INSERT INTO event (volume_id, kind, payload) VALUES (?, ?, ?)",
        (volume_id, kind, json.dumps(payload, ensure_ascii=False)),
    )
    return int(cur.lastrowid or 0)


def latest_event(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> dict[str, Any] | None:
    """Payload of the newest event of ``kind`` for a volume, or None."""
    row = conn.execute(
        "SELECT payload FROM event WHERE volume_id = ? AND kind = ? ORDER BY id DESC LIMIT 1",
        (volume_id, kind),
    ).fetchone()
    if row is None:
        return None
    payload: dict[str, Any] = json.loads(row["payload"])
    return payload


def last_event_id(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM event").fetchone()[0])


def events_after(conn: sqlite3.Connection, *, after_id: int, kind: str) -> list[EventRow]:
    """Events of ``kind`` newer than ``after_id``, oldest first (SSE watcher)."""
    rows = conn.execute(
        "SELECT id, volume_id, kind, payload, created_at FROM event "
        "WHERE id > ? AND kind = ? ORDER BY id",
        (after_id, kind),
    ).fetchall()
    return [EventRow(**{**dict(r), "payload": json.loads(r["payload"])}) for r in rows]


_EVENT_SELECT = "SELECT e.id, e.volume_id, e.kind, e.payload, e.created_at FROM event e "


def _event_row(row: sqlite3.Row) -> EventRow:
    return EventRow(**{**dict(row), "payload": json.loads(row["payload"])})


def get_event(conn: sqlite3.Connection, event_id: int, *, kind: str) -> EventRow:
    """One event of ``kind`` by id; NotFoundError for another kind (ids come from a page)."""
    row = conn.execute(_EVENT_SELECT + "WHERE e.id = ? AND e.kind = ?", (event_id, kind))
    return _event_row(one_row(row.fetchone(), f"sự kiện {event_id}"))


def latest_event_row(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> EventRow | None:
    """The newest event of ``kind`` for a volume, with its id and time."""
    row = conn.execute(
        _EVENT_SELECT + "WHERE e.volume_id = ? AND e.kind = ? ORDER BY e.id DESC LIMIT 1",
        (volume_id, kind),
    ).fetchone()
    return None if row is None else _event_row(row)


def latest_series_event(conn: sqlite3.Connection, *, series_id: int, kind: str) -> EventRow | None:
    """The newest event of ``kind`` on any volume of a series (archived ones included)."""
    row = conn.execute(
        _EVENT_SELECT + "JOIN volume v ON v.id = e.volume_id "
        "WHERE v.series_id = ? AND e.kind = ? ORDER BY e.id DESC LIMIT 1",
        (series_id, kind),
    ).fetchone()
    return None if row is None else _event_row(row)


def event_answering(conn: sqlite3.Connection, *, kind: str, event_id: int) -> EventRow | None:
    """The first event of ``kind`` whose payload names ``event_id`` as its ``ref``."""
    row = conn.execute(
        _EVENT_SELECT + "WHERE e.kind = ? AND json_extract(e.payload, '$.ref') = ? "
        "ORDER BY e.id LIMIT 1",
        (kind, event_id),
    ).fetchone()
    return None if row is None else _event_row(row)


def list_events(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> list[dict[str, Any]]:
    """Payloads of every event of ``kind`` for a volume, oldest first."""
    rows = conn.execute(
        "SELECT payload FROM event WHERE volume_id = ? AND kind = ? ORDER BY id",
        (volume_id, kind),
    ).fetchall()
    return [json.loads(r["payload"]) for r in rows]


# Who held a volume number of a series, kept so a volume moved back finds its notebook entries
# (ADR-0028): a departure, or (without a volume) the number going to another volume.
SERIES_PLACE = "series.place"


def note_departure(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    series_id: int,
    ordinal: int,
    state: dict[str, Any],
) -> None:
    payload = {**state, "series_id": series_id, "ordinal": ordinal}
    add_event(conn, volume_id=volume_id, kind=SERIES_PLACE, payload=payload)


def note_number_taken(conn: sqlite3.Connection, *, series_id: int, ordinal: int) -> None:
    payload = {"series_id": series_id, "ordinal": ordinal}
    add_event(conn, volume_id=None, kind=SERIES_PLACE, payload=payload)


def last_departure(conn: sqlite3.Connection, *, volume_id: int, series_id: int) -> EventRow | None:
    """How this volume last left that series, unless its number there had another holder since."""
    of_series = "WHERE e.kind = ? AND json_extract(e.payload, '$.series_id') = ? "
    row = conn.execute(
        _EVENT_SELECT + of_series + "AND e.volume_id = ? ORDER BY e.id DESC LIMIT 1",
        (SERIES_PLACE, series_id, volume_id),
    ).fetchone()
    if row is None:
        return None
    left = _event_row(row)
    later = conn.execute(
        "SELECT 1 FROM event e "
        + of_series
        + "AND json_extract(e.payload, '$.ordinal') = ? AND e.id > ? LIMIT 1",
        (SERIES_PLACE, series_id, left.payload["ordinal"], left.id),
    ).fetchone()
    return left if later is None else None


def exported_over(conn: sqlite3.Connection, export: EventRow) -> bool:
    """Another volume's later export was written to the same file (names follow series and
    number, which can change hands)."""
    row = conn.execute(
        "SELECT 1 FROM event WHERE kind = ? AND id > ? AND volume_id != ? "
        "AND json_extract(payload, '$.output') = ? LIMIT 1",
        (export.kind, export.id, export.volume_id, export.payload.get("output")),
    ).fetchone()
    return row is not None


# A dismissed rule suggestion is a series-wide choice kept in the event log, not a table of its
# own: it is append-only like the log, and needs no migration.
SUGGESTION_DISMISSED = "rule_suggestion_dismissed"


def dismiss_suggestion(
    conn: sqlite3.Connection, *, volume_id: int, series_id: int, old: str, new: str
) -> None:
    key = (nfc(old), nfc(new))
    with transaction(conn):
        if key in dismissed_suggestions(conn, series_id):
            return
        add_event(
            conn,
            volume_id=volume_id,
            kind=SUGGESTION_DISMISSED,
            payload={"series_id": series_id, "old": key[0], "new": key[1]},
        )


def dismissed_suggestions(conn: sqlite3.Connection, series_id: int) -> set[tuple[str, str]]:
    """(old, new) corrections the reader asked not to be suggested again for this series."""
    rows = conn.execute(
        "SELECT json_extract(payload, '$.old') AS old, json_extract(payload, '$.new') AS new "
        "FROM event WHERE kind = ? AND json_extract(payload, '$.series_id') = ?",
        (SUGGESTION_DISMISSED, series_id),
    ).fetchall()
    return {(str(r["old"]), str(r["new"])) for r in rows}


def newest_event_id(conn: sqlite3.Connection, volume_id: int, kind: str) -> int:
    row = conn.execute(
        "SELECT MAX(id) FROM event WHERE volume_id = ? AND kind = ?", (volume_id, kind)
    ).fetchone()
    return int(row[0] or 0)
