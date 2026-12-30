"""The event log of a volume or series, and the small states kept in it."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Collection, Sequence
from pathlib import Path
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


def replace_event(
    conn: sqlite3.Connection, *, volume_id: int, kind: str, payload: dict[str, Any]
) -> int:
    """Add an event in place of the volume's earlier ones of ``kind``: a state, not a history."""
    new = add_event(conn, volume_id=volume_id, kind=kind, payload=payload)
    conn.execute(
        "DELETE FROM event WHERE volume_id = ? AND kind = ? AND id <> ?", (volume_id, kind, new)
    )
    return new


def move_events(conn: sqlite3.Connection, *, from_volume: int, to_volume: int, kind: str) -> None:
    conn.execute(
        "UPDATE event SET volume_id = ? WHERE volume_id = ? AND kind = ?",
        (to_volume, from_volume, kind),
    )


def delete_events(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> None:
    """Delete them, but only empty the newest event of all: SQLite would give its id out again,
    and a job that looks for a stop asked for after that id would not see the next one."""
    conn.execute(
        "UPDATE event SET kind = 'deleted', payload = '{}' "
        "WHERE id = (SELECT MAX(id) FROM event) AND volume_id = ? AND kind = ?",
        (volume_id, kind),
    )
    conn.execute("DELETE FROM event WHERE volume_id = ? AND kind = ?", (volume_id, kind))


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


def list_events(
    conn: sqlite3.Connection, *, volume_id: int, kind: str, after_id: int = 0
) -> list[dict[str, Any]]:
    """Payloads of every event of ``kind`` for a volume, oldest first."""
    rows = conn.execute(
        "SELECT payload FROM event WHERE volume_id = ? AND kind = ? AND id > ? ORDER BY id",
        (volume_id, kind, after_id),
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


def note_number_taken(conn: sqlite3.Connection, *, series_id: int, ordinal: int | None) -> None:
    """The notebook entries of this number are its new holder's now; None: of every number (the
    notebook itself went)."""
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
    number = int(left.payload["ordinal"])
    gone = number_taken_since(conn, series_id=series_id, ordinal=number, after_id=left.id)
    return None if gone else left


def number_taken_since(
    conn: sqlite3.Connection, *, series_id: int, ordinal: int, after_id: int
) -> bool:
    """Another volume held this number after that event, or the notebook went."""
    row = conn.execute(
        "SELECT 1 FROM event WHERE kind = ? AND id > ? "
        "AND json_extract(payload, '$.series_id') = ? "
        "AND (json_extract(payload, '$.ordinal') = ? "
        "OR json_extract(payload, '$.ordinal') IS NULL) LIMIT 1",
        (SERIES_PLACE, after_id, series_id, ordinal),
    ).fetchone()
    return row is not None


def departures(
    conn: sqlite3.Connection, *, series_id: int, ordinals: Collection[int]
) -> list[EventRow]:
    """The volumes that left the series from one of these numbers and may still come back to
    their notebook entries."""
    rows = conn.execute(
        "SELECT DISTINCT volume_id FROM event WHERE kind = ? AND volume_id IS NOT NULL "
        "AND json_extract(payload, '$.series_id') = ? ORDER BY volume_id",
        (SERIES_PLACE, series_id),
    ).fetchall()
    found = (last_departure(conn, volume_id=r[0], series_id=series_id) for r in rows)
    return [left for left in found if left is not None and left.payload["ordinal"] in ordinals]


def number_vacated(conn: sqlite3.Connection, *, series_id: int, ordinal: int) -> bool:
    """A volume that left the series, or was removed, had this number: the notebook may still
    hold entries about it."""
    row = conn.execute(
        "SELECT 1 FROM event e LEFT JOIN volume v ON v.id = e.volume_id "
        "WHERE json_extract(e.payload, '$.ordinal') = ? AND e.volume_id IS NOT NULL "
        "AND ((e.kind = ? AND json_extract(e.payload, '$.series_id') = ?) "
        "OR (e.kind = 'removed' "
        "AND COALESCE(json_extract(e.payload, '$.series_id'), v.series_id) = ?)) LIMIT 1",
        (ordinal, SERIES_PLACE, series_id, series_id),
    ).fetchone()
    return row is not None


# New numbers in a series: its volumes' numbers and its notebook, before and after.
SERIES_RENUMBERED = "series.renumbered"


def renumberings_to(conn: sqlite3.Connection, *, series_id: int, digest: str) -> list[EventRow]:
    """The renumberings that left this notebook, newest first."""
    rows = conn.execute(
        _EVENT_SELECT + "WHERE e.kind = ? AND json_extract(e.payload, '$.series_id') = ? "
        "AND json_extract(e.payload, '$.digest_after') = ? ORDER BY e.id DESC",
        (SERIES_RENUMBERED, series_id, digest),
    ).fetchall()
    return [_event_row(r) for r in rows]


def export_to(conn: sqlite3.Connection, path: Path, *, out_dir: Path) -> EventRow | None:
    """The last export that was written to ``path``; None: YomiFlow has not written it.

    A library that was moved keeps its old folder in the log. In its ``out_dir``, and only there, a
    file is known by the end of its path too: elsewhere a file that merely has the name of an
    export is somebody's own. So is one here, when the export went to another folder that is
    called the same: 0.4.0 did not write that down, but the library's own folder has its books
    beside it, and the log of the import says where they were."""
    output = "json_extract(e.payload, '$.output')"
    select = f"{_EVENT_SELECT}WHERE e.kind = 'export' AND e.volume_id IS NOT NULL AND "
    newest = " ORDER BY e.id DESC LIMIT 1"
    path = path.resolve()  # as the export wrote it down
    row = conn.execute(f"{select}{output} = ?{newest}", (str(path),)).fetchone()
    if row is None and path.parent == out_dir.resolve():
        rows = conn.execute(
            f"{select}(substr({output}, -length(:unix)) = :unix "
            f"OR substr({output}, -length(:win)) = :win) "
            f"AND NOT COALESCE(json_extract(e.payload, '$.{ELSEWHERE}'), 0) ORDER BY e.id DESC",
            {
                "unix": f"/{out_dir.name}/{path.name}",
                "win": f"\\{out_dir.name}\\{path.name}",
            },
        )
        row = next((r for r in rows if _from_library(conn, r, f"{out_dir.name}/{path.name}")), None)
    return None if row is None else _event_row(row)


def _from_library(conn: sqlite3.Connection, row: sqlite3.Row, end: str) -> bool:
    payload = json.loads(row["payload"])
    if ELSEWHERE in payload:
        return True  # the query left out those that went elsewhere
    root = str(payload["output"])[: -len(end)]  # with its separator
    books = f"{root}books{root[-1]}"
    return (
        conn.execute(
            "SELECT 1 FROM volume WHERE substr(source_path, 1, length(:b)) = :b LIMIT 1",
            {"b": books},
        ).fetchone()
        is not None
    )


# In an export's payload: the newest event, and the time of the newest line, when it began to read;
# whether it went to a folder other than the library's own (not kept before 0.5.0).
READ_AFTER = "read_after"
NEWEST_LINE = "newest_line"
ELSEWHERE = "elsewhere"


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


# The reader took a volume (or some chapters) back to untranslated, or a series' notebook away.
VOLUME_RESET = "reset.volume"  # {"lines", "hand_edits": removed ones}
CHAPTERS_RESET = "reset.chapters"  # the same and {"chapters": ids}
NOTEBOOK_RESET = "reset.notebook"  # one per volume of the series


def event_since(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    kind: str,
    resets: Sequence[str] = (VOLUME_RESET,),
) -> EventRow | None:
    """The newest event of ``kind`` unless the volume was reset after it: an export or a review
    of text that is gone says nothing about the volume any more."""
    row = latest_event_row(conn, volume_id=volume_id, kind=kind)
    if row is None:
        return None
    # An export is recorded once the file is there; what counts is when it read the lines.
    seen = int(row.payload.get(READ_AFTER, row.id))
    if reset_since(conn, volume_id=volume_id, event_id=seen, resets=resets):
        return None
    return row


def series_left(conn: sqlite3.Connection, volume_id: int) -> set[int]:
    """Every series this volume was moved out of, before a reimport gave it a new id too."""
    rows = conn.execute(
        "WITH RECURSIVE same(id) AS (SELECT ? UNION SELECT e.volume_id FROM event e "
        "JOIN same ON e.kind = 'replaced' AND json_extract(e.payload, '$.by') = same.id) "
        "SELECT DISTINCT json_extract(e.payload, '$.series_id') FROM event e "
        "JOIN same ON e.volume_id = same.id WHERE e.kind = ?",
        (volume_id, SERIES_PLACE),
    ).fetchall()
    return {int(r[0]) for r in rows}


def reset_since(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    event_id: int,
    resets: Sequence[str] = (VOLUME_RESET,),
) -> bool:
    return any(newest_event_id(conn, volume_id, kind) > event_id for kind in resets)


def newest_event_id(conn: sqlite3.Connection, volume_id: int, kind: str) -> int:
    row = conn.execute(
        "SELECT MAX(id) FROM event WHERE volume_id = ? AND kind = ?", (volume_id, kind)
    ).fetchone()
    return int(row[0] or 0)
