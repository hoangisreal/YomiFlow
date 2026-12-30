"""Translated lines. Every write to one in the library is here, behind the ``human_locked``
guard. Locked lines are dropped by ``remove_hand_edits``, when the reader asked for just that, and
by ``runs.reset_chapter_in_copy``, only in a scratch copy; ``take_back_hand_edit`` unlocks the
ones the reader's own bulk apply wrote, when they undo it."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import HumanLockedError, NotFoundError, StoreError
from yomiflow.infra.store.repo.events import CHAPTERS_RESET, VOLUME_RESET, series_left
from yomiflow.infra.store.repo.rows import (
    AttemptRow,
    ChapterProgress,
    HandEditRow,
    MachineLineRow,
    TranslationRow,
    TryRow,
    id_marks,
    nfc,
    one_row,
)
from yomiflow.infra.store.repo.runs import cache_put
from yomiflow.infra.store.repo.segments import get_segment
from yomiflow.infra.store.repo.volumes import get_volume

MACHINE_ORIGINS = frozenset({"llm", "fallback", "cache"})
# Short lines ("Yes.", "…!") recur with different speakers; only longer hand edits are reused
# across the series, so one fix never locks the wrong register everywhere.
OVERRIDE_MIN_CHARS = 40


def carry_translation(
    conn: sqlite3.Connection, *, segment_id: int, tr: TranslationRow, notes: str
) -> None:
    """Copy a translation onto a freshly created segment (reimport), lock state included.

    Only for new segments that have no translation yet, inside the caller's transaction; the
    attempt log records where the text came from.
    """
    record_attempt(
        conn,
        segment_id=segment_id,
        text=tr.text,
        origin=tr.origin,
        model=tr.model,
        cache_key=None,
        valid=True,
        error="carried over by reimport",
    )
    conn.execute(
        "INSERT INTO translation (segment_id, text, origin, model, cache_key, notes, flag, "
        "human_locked, locked_at, raw_text) VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
        (
            segment_id,
            tr.text,
            tr.origin,
            tr.model,
            notes,
            tr.flag,
            int(tr.human_locked),
            tr.locked_at,
            tr.raw_text,
        ),
    )


# ------------------------------------------------------------------ translations + lock guard
_TRANSLATION_SELECT = (
    "SELECT segment_id, text, origin, model, cache_key, notes, flag, human_locked, locked_at, "
    "updated_at, raw_text FROM translation "
)


def get_translations(
    conn: sqlite3.Connection, segment_ids: Sequence[int]
) -> dict[int, TranslationRow]:
    rows = conn.execute(
        _TRANSLATION_SELECT + "WHERE segment_id IN (SELECT value FROM json_each(?))",
        (id_marks(segment_ids),),
    ).fetchall()
    return {int(r["segment_id"]): TranslationRow(**dict(r)) for r in rows}


def record_attempt(
    conn: sqlite3.Connection,
    *,
    segment_id: int,
    text: str,
    origin: str,
    model: str | None,
    cache_key: str | None,
    valid: bool,
    error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO translation_attempt "
        "(segment_id, text, origin, model, cache_key, valid, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (segment_id, text, origin, model, cache_key, int(valid), error),
    )


def write_machine_translation(
    conn: sqlite3.Connection,
    *,
    segment_id: int,
    text: str,
    origin: str,
    model: str | None,
    cache_key: str | None,
    notes: str = "",
    flag: str | None = None,
    raw_text: str | None = None,
) -> bool:
    """The single write path for machine text. Raises :class:`HumanLockedError` on a locked row.

    Returns False, writing nothing (not even an attempt), when a --dry-run's echo would replace
    a real translation: the echo is the English source, never a better text.

    ``raw_text`` is the model's text before replacement rules (None = ``text`` is raw). It is
    what the cache keeps, so a cache hit or a later rule run starts from it, never from text the
    rules already rewrote.
    """
    if origin not in MACHINE_ORIGINS:
        raise StoreError(f"machine write with non-machine origin {origin!r}")
    text = nfc(text)
    raw = text if raw_text is None else nfc(raw_text)
    stored_raw = None if raw == text else raw
    with transaction(conn):
        row = conn.execute(
            "SELECT human_locked, model FROM translation WHERE segment_id = ?", (segment_id,)
        ).fetchone()
        if row is not None and row["human_locked"]:
            raise HumanLockedError(segment_id)
        if model == DRY_RUN_MODEL and row is not None and row["model"] != DRY_RUN_MODEL:
            return False
        record_attempt(
            conn,
            segment_id=segment_id,
            text=text,
            origin=origin,
            model=model,
            cache_key=cache_key,
            valid=True,
        )
        # The WHERE on the upsert is the second guard layer, in case the check above is bypassed.
        conn.execute(
            "INSERT INTO translation "
            "(segment_id, text, origin, model, cache_key, notes, flag, raw_text) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT (segment_id) DO UPDATE SET text = excluded.text, "
            "origin = excluded.origin, model = excluded.model, cache_key = excluded.cache_key, "
            "notes = excluded.notes, flag = excluded.flag, raw_text = excluded.raw_text, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE translation.human_locked = 0",
            (segment_id, text, origin, model, cache_key, notes, flag, stored_raw),
        )
        # Only primary-model output is cached: the key names the primary model, and fallback
        # text served from cache would lose its "fallback" flag. The raw text is cached, not the
        # rule output: rules may change, and a hit runs the current ones once.
        if cache_key and origin == "llm":
            cache_put(conn, key=cache_key, text=raw, notes=notes, model=model)
    return True


# The machine text a hand edit replaced is the newest valid machine attempt of the line (a hand
# edit clears ``raw_text``, and the attempt log is append-only). A line a reimport carried over
# has no attempt of its own: fall back to the newest attempt for the same source in the series.
# The literals mirror MACHINE_ORIGINS; the dry-run echo is the English source, never a baseline.
_HAND_EDITS = (
    "SELECT s.id AS segment_id, s.volume_id, s.source_hash, s.plain_text, t.text, COALESCE("
    "(SELECT a.text FROM translation_attempt a WHERE a.segment_id = s.id AND a.valid = 1 "
    " AND a.origin IN ('llm', 'fallback', 'cache') AND COALESCE(a.model, '') <> :echo "
    " ORDER BY a.id DESC LIMIT 1), "
    "(SELECT a.text FROM translation_attempt a JOIN segment s2 ON s2.id = a.segment_id "
    " JOIN volume v2 ON v2.id = s2.volume_id "
    " WHERE s2.source_hash = s.source_hash AND v2.series_id = v.series_id AND a.valid = 1 "
    " AND a.origin IN ('llm', 'fallback', 'cache') AND COALESCE(a.model, '') <> :echo "
    " ORDER BY a.id DESC LIMIT 1)) AS machine_text "
    "FROM translation t JOIN segment s ON s.id = t.segment_id JOIN volume v ON v.id = s.volume_id "
    "WHERE v.series_id = :series AND v.archived_at IS NULL AND t.origin IN ('human', 'override') "
    "ORDER BY v.ordinal, s.chapter_id, s.ordinal"
)


def hand_edits(conn: sqlite3.Connection, series_id: int) -> list[HandEditRow]:
    """Hand-edited lines of a series' active volumes with the machine text each replaced."""
    rows = conn.execute(_HAND_EDITS, {"series": series_id, "echo": DRY_RUN_MODEL}).fetchall()
    return [HandEditRow(**dict(r)) for r in rows]


def machine_lines(conn: sqlite3.Connection, series_id: int) -> list[MachineLineRow]:
    """Unlocked machine text of a series' active volumes: what a new replacement rule rewrites."""
    rows = conn.execute(
        "SELECT s.id AS segment_id, s.plain_text, t.text FROM translation t "
        "JOIN segment s ON s.id = t.segment_id JOIN volume v ON v.id = s.volume_id "
        "WHERE v.series_id = ? AND v.archived_at IS NULL AND t.human_locked = 0 "
        "AND t.origin IN ('llm', 'fallback', 'cache') AND COALESCE(t.model, '') <> ? "
        "ORDER BY v.ordinal, s.chapter_id, s.ordinal",
        (series_id, DRY_RUN_MODEL),
    ).fetchall()
    return [MachineLineRow(**dict(r)) for r in rows]


# A line whose machine text is out of date but still in the book. ``stale``: a re-translation
# left it behind. ``restart``: the reader started the volume over, so it counts as not translated
# and every run asks for it until new text replaces it.
RESTART_FLAG = "restart"
OLD_TEXT_FLAGS = frozenset({"stale", RESTART_FLAG})


def flag_stale(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> None:
    """Mark machine text that a re-translation is to replace or failed to (out of date)."""
    conn.execute(
        "UPDATE translation SET flag = 'stale' WHERE human_locked = 0 AND flag IS NOT ? "
        "AND segment_id IN (SELECT value FROM json_each(?))",
        (RESTART_FLAG, id_marks(segment_ids)),
    )


def flag_restart(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> int:
    """Ask for these lines again from nothing; how many. Hand edits stay as they are."""
    return conn.execute(
        "UPDATE translation SET flag = ? WHERE human_locked = 0 "
        "AND segment_id IN (SELECT value FROM json_each(?))",
        (RESTART_FLAG, id_marks(segment_ids)),
    ).rowcount


def settled(translations: Mapping[int, TranslationRow]) -> dict[int, TranslationRow]:
    """Without the lines whose old text only stays until a start-over replaces it."""
    return {sid: t for sid, t in translations.items() if t.human_locked or t.flag != RESTART_FLAG}


def current(translations: Mapping[int, TranslationRow]) -> dict[int, TranslationRow]:
    """The lines a review may read: without old text about to go. Paying to judge or polish it is
    waste, and an edit would take off the mark that says it is old."""
    return {
        sid: t for sid, t in translations.items() if t.human_locked or t.flag not in OLD_TEXT_FLAGS
    }


def editable(translations: Mapping[int, TranslationRow]) -> dict[int, TranslationRow]:
    """The lines an editing step may work on: current, and not the reader's own."""
    return {sid: t for sid, t in current(translations).items() if not t.human_locked}


def count_stale(conn: sqlite3.Connection, volume_id: int) -> int:
    """Segments of a volume still carrying text a re-translation was to replace."""
    row = conn.execute(
        "SELECT COUNT(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.human_locked = 0 AND t.flag IN ('stale', ?)",
        (volume_id, RESTART_FLAG),
    ).fetchone()
    return int(row[0])


def set_human_translation(conn: sqlite3.Connection, *, segment_id: int, text: str) -> None:
    """Hand edit: lock the segment and remember the text for the same source across volumes."""
    text = nfc(text)
    with transaction(conn):
        seg = get_segment(conn, segment_id)
        series_id = int(
            one_row(
                conn.execute(
                    "SELECT series_id FROM volume WHERE id = ?", (seg.volume_id,)
                ).fetchone(),
                "tập",
            )["series_id"]
        )
        record_attempt(
            conn,
            segment_id=segment_id,
            text=text,
            origin="human",
            model=None,
            cache_key=None,
            valid=True,
        )
        conn.execute(
            "INSERT INTO translation (segment_id, text, origin, human_locked, locked_at) "
            "VALUES (?, ?, 'human', 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')) "
            "ON CONFLICT (segment_id) DO UPDATE SET text = excluded.text, origin = 'human', "
            "human_locked = 1, locked_at = excluded.locked_at, model = NULL, cache_key = NULL, "
            "flag = NULL, raw_text = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
            (segment_id, text),
        )
        if len(seg.plain_text) >= OVERRIDE_MIN_CHARS:
            conn.execute(
                "INSERT INTO human_override (series_id, source_hash, text) VALUES (?, ?, ?) "
                "ON CONFLICT (series_id, source_hash) DO UPDATE SET text = excluded.text",
                (series_id, seg.source_hash, text),
            )


def override_text(conn: sqlite3.Connection, segment_id: int) -> str | None:
    """The series' remembered hand edit for this line's source, if any."""
    row = conn.execute(
        "SELECT o.text FROM segment s JOIN volume v ON v.id = s.volume_id "
        "JOIN human_override o ON o.series_id = v.series_id AND o.source_hash = s.source_hash "
        "WHERE s.id = ?",
        (segment_id,),
    ).fetchone()
    return None if row is None else str(row["text"])


def as_written(current: TranslationRow | None, written: TranslationRow) -> bool:
    """Still the very hand edit ``written`` was: not edited, unlocked or relocked since."""
    return (
        current is not None
        and current.human_locked
        and (current.origin, current.text, current.locked_at)
        == (written.origin, written.text, written.locked_at)
    )


def take_back_hand_edit(
    conn: sqlite3.Connection,
    *,
    written: TranslationRow,
    before: TranslationRow,
    override_before: str | None,
) -> bool:
    """Undo a hand edit the reader made by taking a suggestion: the machine line it replaced comes
    back, unlocked, and the series forgets the edit. False (nothing written) once the line is no
    longer as that edit left it: what the reader did since stays. Notes are not touched."""
    with transaction(conn):
        changed = conn.execute(
            "UPDATE translation SET text = ?, origin = ?, model = ?, cache_key = ?, flag = ?, "
            "raw_text = ?, human_locked = 0, locked_at = NULL, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE segment_id = ? AND human_locked = 1 AND origin = 'human' AND text = ? "
            "AND locked_at = ?",
            (
                before.text,
                before.origin,
                before.model,
                before.cache_key,
                before.flag,
                before.raw_text,
                written.segment_id,
                written.text,
                written.locked_at,
            ),
        ).rowcount
        if not changed:
            return False
        record_attempt(
            conn,
            segment_id=written.segment_id,
            text=before.text,
            origin=before.origin,
            model=before.model,
            cache_key=None,
            valid=True,
            error="suggestion undone",
        )
        _forget_override(conn, written, override_before)
    return True


def _forget_override(
    conn: sqlite3.Connection, written: TranslationRow, override_before: str | None
) -> None:
    """In every series the volume has been in (a move copies hand edits, ADR-0028), unless a line
    the reader still holds there says the same."""
    seg = get_segment(conn, written.segment_id)
    home = get_volume(conn, seg.volume_id).series_id
    for series_id in {home} | series_left(conn, seg.volume_id):
        held = conn.execute(
            "SELECT 1 FROM translation t JOIN segment s ON s.id = t.segment_id "
            "JOIN volume v ON v.id = s.volume_id WHERE v.series_id = ? AND v.archived_at IS NULL "
            "AND s.source_hash = ? AND t.human_locked = 1 AND t.origin = 'human' AND t.text = ?",
            (series_id, seg.source_hash, written.text),
        ).fetchone()
        if held is not None:
            continue
        key = (series_id, seg.source_hash, written.text)
        where = "WHERE series_id = ? AND source_hash = ? AND text = ?"
        if override_before is None:
            conn.execute("DELETE FROM human_override " + where, key)
        else:
            conn.execute("UPDATE human_override SET text = ? " + where, (override_before, *key))


def replace_unlocked_text(conn: sqlite3.Connection, *, segment_id: int, text: str) -> None:
    """A find/replace on a line that is not locked: the text changes, the line stays as it was
    (origin, model, unlocked, so a later run may translate it again). The new text is also the
    new base for replacement rules, so applying them does not undo the replace."""
    text = nfc(text)
    with transaction(conn):
        row = one_row(
            conn.execute(
                "SELECT human_locked, origin, model FROM translation WHERE segment_id = ?",
                (segment_id,),
            ).fetchone(),
            f"bản dịch của đoạn {segment_id}",
        )
        if row["human_locked"]:
            raise HumanLockedError(segment_id)
        record_attempt(
            conn,
            segment_id=segment_id,
            text=text,
            origin=str(row["origin"]),
            model=row["model"],
            cache_key=None,
            valid=True,
            error="find/replace",
        )
        conn.execute(
            "UPDATE translation SET text = ?, raw_text = NULL, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE segment_id = ? AND human_locked = 0",
            (text, segment_id),
        )


def unlock_translation(conn: sqlite3.Connection, *, segment_id: int) -> None:
    """Explicit user action: the text stays, but machine passes may replace it again."""
    with transaction(conn):
        seg = get_segment(conn, segment_id)
        conn.execute(
            "UPDATE translation SET human_locked = 0, locked_at = NULL WHERE segment_id = ?",
            (segment_id,),
        )
        own = get_volume(conn, seg.volume_id).series_id
        conn.execute(
            "DELETE FROM human_override WHERE series_id = ? AND source_hash = ?",
            (own, seg.source_hash),
        )
        # Also in the series the volume has left, or moving it back would lock the line again;
        # but only this line's own edits, not what was typed for another volume there since, and
        # not while a volume there still has the line locked: its edit is for the next ones too.
        conn.executemany(
            "DELETE FROM human_override WHERE series_id = ? AND source_hash = ? AND text IN "
            "(SELECT text FROM translation WHERE segment_id = ? UNION "
            "SELECT text FROM translation_attempt WHERE segment_id = ? AND origin = 'human') "
            "AND NOT EXISTS (SELECT 1 FROM translation t JOIN segment s ON s.id = t.segment_id "
            "JOIN volume v ON v.id = s.volume_id WHERE t.human_locked = 1 "
            "AND v.series_id = human_override.series_id "
            "AND s.source_hash = human_override.source_hash)",
            [
                (sid, seg.source_hash, segment_id, segment_id)
                for sid in series_left(conn, seg.volume_id) - {own}
            ],
        )


def set_translation_notes(conn: sqlite3.Connection, *, segment_id: int, notes: str) -> None:
    """Replace a line's notes only (a translator's note written or removed by hand, ADR-0019).

    Text, origin and lock stay as they are: a note is not a hand edit of the line, so it does not
    lock it, and on a locked line the lock triggers allow it because the origin stays human.
    """
    with transaction(conn):
        cur = conn.execute(
            "UPDATE translation SET notes = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE segment_id = ?",
            (notes, segment_id),
        )
        if cur.rowcount == 0:
            raise NotFoundError(f"bản dịch của đoạn {segment_id}")


def apply_overrides(conn: sqlite3.Connection, *, volume_id: int) -> int:
    """Lock segments whose source text the user already fixed elsewhere in the series."""
    with transaction(conn):
        rows = conn.execute(
            "SELECT s.id AS segment_id, o.text FROM segment s "
            "JOIN volume v ON v.id = s.volume_id "
            "JOIN human_override o ON o.series_id = v.series_id AND o.source_hash = s.source_hash "
            "LEFT JOIN translation t ON t.segment_id = s.id "
            "WHERE s.volume_id = ? AND COALESCE(t.human_locked, 0) = 0",
            (volume_id,),
        ).fetchall()
        for r in rows:
            conn.execute(
                "INSERT INTO translation (segment_id, text, origin, human_locked, locked_at) "
                "VALUES (?, ?, 'override', 1, strftime('%Y-%m-%dT%H:%M:%fZ', 'now')) "
                "ON CONFLICT (segment_id) DO UPDATE SET text = excluded.text, origin = 'override', "
                "model = NULL, human_locked = 1, locked_at = excluded.locked_at, raw_text = NULL, "
                "flag = NULL "
                "WHERE translation.human_locked = 0",
                (r["segment_id"], r["text"]),
            )
    return len(rows)


def copy_overrides(conn: sqlite3.Connection, *, volume_id: int, to_series: int) -> None:
    """Remember the volume's hand edits in another series too; what that series has stays."""
    conn.execute(
        "INSERT OR IGNORE INTO human_override (series_id, source_hash, text, created_at) "
        "SELECT ?, o.source_hash, o.text, o.created_at FROM human_override o "
        "JOIN volume v ON v.series_id = o.series_id "
        "WHERE v.id = ? AND o.source_hash IN "
        "(SELECT source_hash FROM segment WHERE volume_id = v.id)",
        (to_series, volume_id),
    )


def clear_machine_translations(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> int:
    """Forget machine output (e.g. before a re-translation); locked rows are never touched."""
    with transaction(conn):
        cur = conn.execute(
            "DELETE FROM translation WHERE human_locked = 0 "
            "AND segment_id IN (SELECT value FROM json_each(?))",
            (id_marks(segment_ids),),
        )
    return cur.rowcount


def remove_hand_edits(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> int:
    """Drop the reader's own lines and forget them for the whole series; how many.

    Only for a reset in which the reader ticked that box and confirmed it (ADR-0007), after a
    backup: no run and no other use case may call it. What was typed stays in the history
    (``translation_attempt``).
    """
    with transaction(conn):
        rows = conn.execute(
            "SELECT t.segment_id, s.volume_id, s.source_hash FROM translation t "
            "JOIN segment s ON s.id = t.segment_id WHERE t.human_locked = 1 "
            "AND t.segment_id IN (SELECT value FROM json_each(?))",
            (id_marks(segment_ids),),
        ).fetchall()
        locked = id_marks([int(r["segment_id"]) for r in rows])
        # Unlock first: the triggers refuse to delete a locked row.
        conn.execute(
            "UPDATE translation SET human_locked = 0, locked_at = NULL "
            "WHERE segment_id IN (SELECT value FROM json_each(?))",
            (locked,),
        )
        conn.execute(
            "DELETE FROM translation WHERE segment_id IN (SELECT value FROM json_each(?))",
            (locked,),
        )
        # Else the next run would put them back, from this volume or another one; or a move back
        # to a series the volume has left would (ADR-0028).
        homes = {
            vid: {get_volume(conn, vid).series_id} | series_left(conn, vid)
            for vid in {int(r["volume_id"]) for r in rows}
        }
        conn.executemany(
            "DELETE FROM human_override WHERE series_id = ? AND source_hash = ?",
            [(sid, r["source_hash"]) for r in rows for sid in homes[int(r["volume_id"])]],
        )
    return len(rows)


def count_lines(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> tuple[int, int]:
    """(machine lines, hand-edited lines) stored for these segments."""
    row = conn.execute(
        "SELECT COALESCE(SUM(human_locked = 0), 0), COALESCE(SUM(human_locked = 1), 0) "
        "FROM translation WHERE segment_id IN (SELECT value FROM json_each(?))",
        (id_marks(segment_ids),),
    ).fetchone()
    return int(row[0]), int(row[1])


# What the offline `echo` provider records as the model: its output is the English source.
DRY_RUN_MODEL = "echo"


def is_dry_run(tr: TranslationRow) -> bool:
    """Echoed source from a --dry-run, not a translation (hand-edited rows never are)."""
    return tr.model == DRY_RUN_MODEL and not tr.human_locked


def has_dry_run(conn: sqlite3.Connection, volume_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.model = ? AND t.human_locked = 0 LIMIT 1",
        (volume_id, DRY_RUN_MODEL),
    ).fetchone()
    return row is not None


def has_machine_text(conn: sqlite3.Connection, volume_id: int) -> bool:
    """Whether a real model's text (not a --dry-run's echo, not a hand edit) is in the volume."""
    row = conn.execute(
        "SELECT 1 FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.model IS NOT ? AND t.human_locked = 0 LIMIT 1",
        (volume_id, DRY_RUN_MODEL),
    ).fetchone()
    return row is not None


def count_dry_run(conn: sqlite3.Connection, volume_id: int) -> int:
    """Lines holding a --dry-run's echo (not counted as translated by `volume_progress`)."""
    row = conn.execute(
        "SELECT COUNT(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.model = ? AND t.human_locked = 0",
        (volume_id, DRY_RUN_MODEL),
    ).fetchone()
    return int(row[0])


def discard_dry_run(conn: sqlite3.Connection, *, volume_id: int) -> int:
    """Forget what a --dry-run wrote in a volume, so a real job translates it instead of
    resuming over (or replaying, or refining) echoed English; locked rows are never touched."""
    with transaction(conn):
        conn.execute(
            "DELETE FROM scene_turn WHERE model = ? AND scene_id IN (SELECT sc.id FROM scene sc "
            "JOIN chapter ch ON ch.id = sc.chapter_id WHERE ch.volume_id = ?)",
            (DRY_RUN_MODEL, volume_id),
        )
        cur = conn.execute(
            "DELETE FROM translation WHERE human_locked = 0 AND model = ? AND segment_id IN "
            "(SELECT id FROM segment WHERE volume_id = ?)",
            (DRY_RUN_MODEL, volume_id),
        )
        if cur.rowcount:
            # Lines are untranslated again: a volume left "translated" would be skipped by the
            # queue after a job that does not finish the volume (retranslate, fix, refine).
            conn.execute(
                "UPDATE volume SET status = 'translating' WHERE id = ? AND status = 'translated'",
                (volume_id,),
            )
    return cur.rowcount


def chapter_progress(conn: sqlite3.Connection, volume_id: int) -> list[ChapterProgress]:
    """Lines, translated lines, and open QA issues per chapter, counted in SQL."""
    rows = conn.execute(
        "SELECT s.chapter_id AS chapter_id, COUNT(*) AS segments, "
        "COALESCE(SUM(t.segment_id IS NOT NULL AND (t.human_locked = 1 OR (t.model IS NOT ? "
        "AND t.flag IS NOT ?))), 0) AS translated, "
        "COALESCE(SUM(COALESCE(q.cnt, 0)), 0) AS open_issues "
        "FROM segment s LEFT JOIN translation t ON t.segment_id = s.id "
        "LEFT JOIN (SELECT segment_id, COUNT(*) AS cnt FROM qa_issue "
        "WHERE volume_id = ? AND resolved = 0 AND severity != 'dev' AND segment_id IS NOT NULL "
        "GROUP BY segment_id) q ON q.segment_id = s.id "
        "WHERE s.volume_id = ? GROUP BY s.chapter_id ORDER BY s.chapter_id",
        (DRY_RUN_MODEL, RESTART_FLAG, volume_id, volume_id),
    ).fetchall()
    return [ChapterProgress(**dict(r)) for r in rows]


def last_change(conn: sqlite3.Connection, volume_id: int) -> str | None:
    """When a line of the volume last got a new text, by a model or by hand."""
    row = conn.execute(
        "SELECT MAX(t.updated_at) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ?",
        (volume_id,),
    ).fetchone()
    return None if row[0] is None else str(row[0])


# With DRY_RUN_MODEL and RESTART_FLAG as its parameters.
_IS_TRANSLATED = "(t.human_locked = 1 OR (t.model IS NOT ? AND t.flag IS NOT ?))"


def translated_sources(conn: sqlite3.Connection, series_id: int, *, but_volume: int) -> list[str]:
    """Plain text of the lines translated in the other volumes of a series (no removed ones),
    where translated means what it does for :func:`volume_progress`."""
    rows = conn.execute(
        "SELECT s.plain_text FROM segment s JOIN volume v ON v.id = s.volume_id "
        "JOIN translation t ON t.segment_id = s.id "
        f"WHERE v.series_id = ? AND v.id != ? AND v.archived_at IS NULL AND {_IS_TRANSLATED}",
        (series_id, but_volume, DRY_RUN_MODEL, RESTART_FLAG),
    )
    return [text for (text,) in rows]


def volume_progress(conn: sqlite3.Connection, volume_id: int) -> tuple[int, int, int]:
    """(segments, translated, open non-dev QA issues) by counting in SQL, without loading rows.

    A --dry-run's echo is the English source, and a started-over line waits for its new text:
    neither counts as translated."""
    total = conn.execute(
        "SELECT COUNT(*) FROM segment WHERE volume_id = ?", (volume_id,)
    ).fetchone()
    done = conn.execute(
        "SELECT COUNT(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        f"WHERE s.volume_id = ? AND {_IS_TRANSLATED}",
        (volume_id, DRY_RUN_MODEL, RESTART_FLAG),
    ).fetchone()
    issues = conn.execute(
        "SELECT COUNT(*) FROM qa_issue WHERE volume_id = ? AND resolved = 0 AND severity != 'dev'",
        (volume_id,),
    ).fetchone()
    return int(total[0]), int(done[0]), int(issues[0])


def list_attempts(conn: sqlite3.Connection, segment_id: int) -> list[AttemptRow]:
    """Valid texts ever written for a segment, newest first (the append-only history)."""
    rows = conn.execute(
        "SELECT id, segment_id, text, origin, model, created_at FROM translation_attempt "
        "WHERE segment_id = ? AND valid = 1 ORDER BY id DESC",
        (segment_id,),
    ).fetchall()
    return [AttemptRow(**dict(r)) for r in rows]


def newest_attempts(conn: sqlite3.Connection, volume_id: int) -> dict[int, tuple[int, bool]]:
    """A model's newest answer for each line: its id, and whether it was good enough."""
    rows = conn.execute(
        "SELECT a.segment_id, a.valid, MAX(a.id) AS newest FROM translation_attempt a "
        "JOIN segment s ON s.id = a.segment_id "
        "WHERE s.volume_id = ? AND a.origin IN ('llm', 'fallback') GROUP BY a.segment_id",
        (volume_id,),
    )
    return {int(r["segment_id"]): (int(r["newest"]), bool(r["valid"])) for r in rows}


def last_failures(conn: sqlite3.Connection, volume_id: int) -> dict[int, str]:
    """Why the newest try failed, per segment of the volume that has no translation at all, or
    only the old text a start-over could not replace. Tries from before a reset do not count: the
    line is simply not translated yet."""
    rows = conn.execute(
        "SELECT a.segment_id, s.chapter_id, a.created_at, a.error, MAX(a.id) "
        "FROM translation_attempt a "
        "JOIN segment s ON s.id = a.segment_id LEFT JOIN translation t ON t.segment_id = s.id "
        "WHERE s.volume_id = ? AND a.valid = 0 AND (t.segment_id IS NULL OR (t.flag = ? AND "
        "a.id = (SELECT MAX(id) FROM translation_attempt WHERE segment_id = s.id))) "
        "GROUP BY a.segment_id",
        (volume_id, RESTART_FLAG),
    ).fetchall()
    whole, chapters = _reset_times(conn, volume_id) if rows else ("", {})
    return {
        int(r["segment_id"]): str(r["error"])
        for r in rows
        if r["error"] and r["created_at"] > max(whole, chapters.get(int(r["chapter_id"]), ""))
    }


def _reset_times(conn: sqlite3.Connection, volume_id: int) -> tuple[str, dict[int, str]]:
    """When the whole volume and when each chapter was last reset ("" = never)."""
    whole = ""
    chapters: dict[int, str] = {}
    for r in conn.execute(
        "SELECT kind, payload, created_at FROM event WHERE volume_id = ? AND kind IN (?, ?) "
        "ORDER BY id",
        (volume_id, VOLUME_RESET, CHAPTERS_RESET),
    ):
        if r["kind"] == VOLUME_RESET:
            whole = str(r["created_at"])
        else:
            chapters.update(dict.fromkeys(json.loads(r["payload"])["chapters"], r["created_at"]))
    return whole, chapters


def failed_tries(
    conn: sqlite3.Connection, segment_ids: Sequence[int], *, limit: int = 10
) -> dict[int, list[TryRow]]:
    """The newest refused tries of each line, newest first."""
    rows = conn.execute(
        "SELECT segment_id, created_at, model, COALESCE(error, '') AS error FROM ("
        "SELECT *, ROW_NUMBER() OVER (PARTITION BY segment_id ORDER BY id DESC) AS n "
        "FROM translation_attempt WHERE valid = 0 "
        "AND segment_id IN (SELECT value FROM json_each(?))) WHERE n <= ? ORDER BY id DESC",
        (id_marks(segment_ids), limit),
    ).fetchall()
    out: dict[int, list[TryRow]] = {}
    for r in rows:
        out.setdefault(int(r["segment_id"]), []).append(TryRow(**dict(r)))
    return out


def get_attempt(conn: sqlite3.Connection, segment_id: int, attempt_id: int) -> AttemptRow:
    """One valid attempt of that segment; anything else is NotFoundError."""
    row = conn.execute(
        "SELECT id, segment_id, text, origin, model, created_at FROM translation_attempt "
        "WHERE id = ? AND segment_id = ? AND valid = 1",
        (attempt_id, segment_id),
    ).fetchone()
    return AttemptRow(**dict(one_row(row, f"lần dịch {attempt_id}")))
