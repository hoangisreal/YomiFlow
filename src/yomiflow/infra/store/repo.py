"""Typed access to the SQLite state: books, translations with the human-lock guard, cache,
LLM usage, checkpoints, QA issues and jobs.

Every function takes the connection first; rows leave this module as pydantic models.
"""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import HumanLockedError, NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import EVENT_KIND as SOURCE_LANG_EVENT

logger = logging.getLogger(__name__)

MACHINE_ORIGINS = frozenset({"llm", "fallback", "cache"})
# Short lines ("Yes.", "…!") recur with different speakers; only longer hand edits are reused
# across the series, so one fix never locks the wrong register everywhere.
OVERRIDE_MIN_CHARS = 40


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True)


class SeriesRow(_Row):
    id: int
    name: str


class VolumeRow(_Row):
    id: int
    series_id: int
    series_name: str
    ordinal: int
    title: str
    source_path: str
    source_sha256: str
    status: str
    created_at: str
    pipeline_version: int
    archived_at: str | None = None
    # "en" or "ja" (ADR-0018): kept as a ``source.lang`` event, so no migration; a volume
    # without one (every volume made before) is English.
    source_lang: str = "en"


class ChapterRow(_Row):
    id: int
    volume_id: int
    ordinal: int
    doc_path: str
    title: str
    token_estimate: int


class SceneRow(_Row):
    id: int
    chapter_id: int
    ordinal: int
    token_estimate: int


class SegmentRow(_Row):
    id: int
    volume_id: int
    chapter_id: int
    scene_id: int
    ordinal: int
    doc_path: str
    doc_index: int
    kind: str
    source_text: str
    plain_text: str
    source_hash: str


class UtteranceRow(_Row):
    segment_id: int
    idx: int
    kind: str
    text: str


class TranslationRow(_Row):
    segment_id: int
    text: str
    origin: str
    model: str | None
    cache_key: str | None
    notes: str
    flag: str | None
    human_locked: bool
    locked_at: str | None
    updated_at: str
    raw_text: str | None = None  # machine text before replacement rules; None = same as text

    @property
    def base_text(self) -> str:
        """The text replacement rules start from, and what a model is shown to revise."""
        return self.text if self.raw_text is None else self.raw_text


class CacheEntry(_Row):
    cache_key: str
    text: str
    notes: str
    model: str | None


class SceneTurnRow(_Row):
    scene_id: int
    request: str
    response: str
    snapshot_hash: str
    model: str


class QaIssueRow(_Row):
    id: int
    volume_id: int
    segment_id: int | None
    severity: str
    code: str
    message: str
    resolved: bool
    created_at: str


class JobRow(_Row):
    id: int
    volume_id: int
    kind: str
    status: str
    progress: float
    message: str
    started_at: str
    finished_at: str | None
    # How a finished job ended, as data: a stable code ("translate", "pipeline_review"…) and its
    # numbers. The app decides and translates from these; `message` is the human summary.
    outcome: str | None = None
    outcome_data: dict[str, int | str] = Field(default_factory=dict)


class CallGroup(_Row):
    purpose: str
    model: str
    calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    errors: int


class CallRow(_Row):
    id: int
    created_at: str
    purpose: str
    model: str
    cost_usd: float
    latency_ms: int
    error: str | None


class CostSummary(_Row):
    calls: int
    input_tokens: int
    output_tokens: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    cost_usd: float


class SpeedSample(_Row):
    calls: int
    latency_ms: int
    output_tokens: int


def model_speed(
    conn: sqlite3.Connection, *, provider: str, model: str, purpose: str, last: int
) -> SpeedSample:
    """Latency and output of a model's latest successful calls for one purpose."""
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(latency_ms), 0) AS latency_ms, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens FROM ("
        "SELECT latency_ms, output_tokens FROM llm_call WHERE provider = ? AND model = ? "
        "AND purpose = ? AND error IS NULL AND output_tokens > 0 AND latency_ms > 0 "
        "ORDER BY id DESC LIMIT ?)",
        (provider, model, purpose, last),
    ).fetchone()
    return SpeedSample(**dict(row))


def series_cost(conn: sqlite3.Connection, series_id: int) -> float:
    """Everything spent on a series, removed and replaced volumes included."""
    row = conn.execute(
        "SELECT COALESCE(SUM(c.cost_usd), 0) FROM llm_call c JOIN volume v ON v.id = c.volume_id "
        "WHERE v.series_id = ?",
        (series_id,),
    ).fetchone()
    return float(row[0])


def find_series(conn: sqlite3.Connection, name: str) -> SeriesRow | None:
    """The series a person typed: exact name first, then ignoring case and NFC/NFD."""
    wanted = unicodedata.normalize("NFC", name).casefold()
    names = list_series(conn)
    return next((s for s in names if s.name == name), None) or next(
        (s for s in names if unicodedata.normalize("NFC", s.name).casefold() == wanted), None
    )


def _rowid(cur: sqlite3.Cursor) -> int:
    if cur.lastrowid is None:
        raise StoreError("insert returned no rowid")
    return cur.lastrowid


def _one(row: sqlite3.Row | None, what: str) -> sqlite3.Row:
    if row is None:
        raise NotFoundError(what)
    return row


# ------------------------------------------------------------------ series / volume / structure
def get_or_create_series(conn: sqlite3.Connection, *, name: str) -> int:
    # Compared composed (NFC) and case-folded: a name pasted from macOS arrives decomposed, or
    # typed in another case, and looks the same, but made a second series with its own notebook
    # (release audit). Rows stored before still match; an exact spelling wins where both exist.
    name = unicodedata.normalize("NFC", name)
    folded = name.casefold()
    with transaction(conn):
        rows = conn.execute("SELECT id, name FROM series ORDER BY id").fetchall()
        composed = [(int(r["id"]), unicodedata.normalize("NFC", r["name"])) for r in rows]
        for sid, have in composed:
            if have == name:
                return sid
        for sid, have in composed:
            if have.casefold() == folded:
                return sid
        return _rowid(conn.execute("INSERT INTO series (name) VALUES (?)", (name,)))


def duplicate_series(conn: sqlite3.Connection) -> list[list[SeriesRow]]:
    """Series whose names are equal once composed (NFC) and case-folded: made before
    get_or_create_series compared composed names, each with its own notebook."""
    groups: dict[str, list[SeriesRow]] = {}
    for row in conn.execute("SELECT id, name FROM series ORDER BY id").fetchall():
        key = unicodedata.normalize("NFC", row["name"]).casefold()
        groups.setdefault(key, []).append(SeriesRow(**dict(row)))
    return [g for g in groups.values() if len(g) > 1]


def get_series(conn: sqlite3.Connection, series_id: int) -> SeriesRow:
    row = conn.execute("SELECT id, name FROM series WHERE id = ?", (series_id,)).fetchone()
    return SeriesRow(**dict(_one(row, f"bộ truyện {series_id}")))


def list_series(conn: sqlite3.Connection) -> list[SeriesRow]:
    rows = conn.execute("SELECT id, name FROM series ORDER BY name").fetchall()
    return [SeriesRow(**dict(r)) for r in rows]


_VOLUME_SELECT = (
    "SELECT v.id, v.series_id, s.name AS series_name, v.ordinal, v.title, v.source_path, "
    "v.source_sha256, v.status, v.created_at, v.pipeline_version, v.archived_at, "
    "COALESCE((SELECT json_extract(e.payload, '$.lang') FROM event e WHERE e.volume_id = v.id "
    f"AND e.kind = '{SOURCE_LANG_EVENT}' ORDER BY e.id DESC LIMIT 1), 'en') AS source_lang "
    "FROM volume v JOIN series s ON s.id = v.series_id"
)


def set_source_lang(conn: sqlite3.Connection, volume_id: int, lang: str) -> None:
    """Record the language a volume is translated from (ADR-0018); the newest record wins."""
    add_event(conn, volume_id=volume_id, kind=SOURCE_LANG_EVENT, payload={"lang": lang})


def create_volume(
    conn: sqlite3.Connection,
    *,
    series_id: int,
    ordinal: int,
    title: str,
    source_path: str,
    source_sha256: str,
    pipeline_version: int = 0,
) -> int:
    return _rowid(
        conn.execute(
            "INSERT INTO volume (series_id, ordinal, title, source_path, source_sha256, "
            "pipeline_version) VALUES (?, ?, ?, ?, ?, ?)",
            (series_id, ordinal, title, source_path, source_sha256, pipeline_version),
        )
    )


def get_volume(conn: sqlite3.Connection, volume_id: int) -> VolumeRow:
    row = conn.execute(_VOLUME_SELECT + " WHERE v.id = ?", (volume_id,)).fetchone()
    return VolumeRow(**dict(_one(row, f"tập {volume_id}")))


def list_volumes(
    conn: sqlite3.Connection, *, series_id: int | None = None, archived: bool = False
) -> list[VolumeRow]:
    """Active volumes; with ``archived`` the removed and replaced ones too."""
    rows = conn.execute(
        _VOLUME_SELECT + " WHERE (? OR v.archived_at IS NULL) AND (? IS NULL OR v.series_id = ?) "
        "ORDER BY s.name, v.archived_at IS NOT NULL, v.ordinal",
        (int(archived), series_id, series_id),
    ).fetchall()
    return [VolumeRow(**dict(r)) for r in rows]


def set_volume_status(conn: sqlite3.Connection, volume_id: int, status: str) -> None:
    conn.execute("UPDATE volume SET status = ? WHERE id = ?", (status, volume_id))


def require_active(conn: sqlite3.Connection, volume_id: int, *, missing_ok: bool = False) -> None:
    """Refuse work on a volume a reimport replaced: it would spend money and write the bible."""
    row = conn.execute("SELECT archived_at FROM volume WHERE id = ?", (volume_id,)).fetchone()
    if row is None and not missing_ok:
        raise NotFoundError(f"tập {volume_id}")
    if row is None or row["archived_at"] is None:
        return
    by = latest_event(conn, volume_id=volume_id, kind="replaced")
    if by is None:
        raise coded(
            StoreError(
                f"tập {volume_id} đã bị gỡ; khôi phục ở mục Đã gỡ của Thư viện "
                f"(dòng lệnh: `yomiflow restore {volume_id}`)"
            ),
            "volume_removed",
            volume=volume_id,
        )
    raise coded(
        StoreError(f"tập {volume_id} đã được thay bằng tập {by['by']} (nhập lại); dùng tập đó"),
        "volume_replaced",
        volume=volume_id,
        by=int(by["by"]),
    )


def carry_dismissals(
    conn: sqlite3.Connection, *, from_segment: int, to_segment: int, text: str
) -> None:
    """Dismissed QA findings on carried text stay dismissed on the new segment."""
    rows = conn.execute(
        "SELECT severity, code, message FROM qa_issue WHERE segment_id = ? AND resolved = 1",
        (from_segment,),
    ).fetchall()
    volume_id = get_segment(conn, to_segment).volume_id
    for r in rows:
        conn.execute(
            "INSERT INTO qa_issue "
            "(volume_id, segment_id, severity, code, message, resolved, fingerprint) "
            "VALUES (?, ?, ?, ?, ?, 1, ?)",
            (
                volume_id,
                to_segment,
                r["severity"],
                r["code"],
                r["message"],
                _qa_fingerprint(to_segment, r["code"], r["message"], text),
            ),
        )


def unarchive_volume(conn: sqlite3.Connection, volume_id: int, *, ordinal: int) -> None:
    conn.execute(
        "UPDATE volume SET archived_at = NULL, ordinal = ? WHERE id = ?", (ordinal, volume_id)
    )


def source_in_use(conn: sqlite3.Connection, source_path: str) -> bool:
    """A volume (active or archived) keeps its book at ``source_path``."""
    row = conn.execute("SELECT 1 FROM volume WHERE source_path = ? LIMIT 1", (source_path,))
    return row.fetchone() is not None


def archive_volume(conn: sqlite3.Connection, volume_id: int) -> None:
    """Hide a replaced volume, intact; its number is freed (ordinal → -id) for the new one."""
    conn.execute(
        "UPDATE volume SET archived_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ordinal = -id "
        "WHERE id = ?",
        (volume_id,),
    )


def move_costs(conn: sqlite3.Connection, *, from_volume: int, to_volume: int) -> None:
    """Spent money follows the reimported volume, so its budget cap keeps counting."""
    conn.execute("UPDATE llm_call SET volume_id = ? WHERE volume_id = ?", (to_volume, from_volume))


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


def set_volume_pipeline(conn: sqlite3.Connection, volume_id: int, version: int) -> None:
    conn.execute("UPDATE volume SET pipeline_version = ? WHERE id = ?", (version, volume_id))


def add_chapter(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    ordinal: int,
    doc_path: str,
    title: str,
    token_estimate: int,
) -> int:
    return _rowid(
        conn.execute(
            "INSERT INTO chapter (volume_id, ordinal, doc_path, title, token_estimate) "
            "VALUES (?, ?, ?, ?, ?)",
            (volume_id, ordinal, doc_path, title, token_estimate),
        )
    )


def add_scene(
    conn: sqlite3.Connection, *, chapter_id: int, ordinal: int, token_estimate: int
) -> int:
    return _rowid(
        conn.execute(
            "INSERT INTO scene (chapter_id, ordinal, token_estimate) VALUES (?, ?, ?)",
            (chapter_id, ordinal, token_estimate),
        )
    )


def add_segment(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    chapter_id: int,
    scene_id: int,
    ordinal: int,
    doc_path: str,
    doc_index: int,
    kind: str,
    source_text: str,
    plain_text: str,
    source_hash: str,
) -> int:
    return _rowid(
        conn.execute(
            "INSERT INTO segment (volume_id, chapter_id, scene_id, ordinal, doc_path, doc_index, "
            "kind, source_text, plain_text, source_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                volume_id,
                chapter_id,
                scene_id,
                ordinal,
                doc_path,
                doc_index,
                kind,
                source_text,
                plain_text,
                source_hash,
            ),
        )
    )


def add_utterance(
    conn: sqlite3.Connection, *, segment_id: int, idx: int, kind: str, text: str
) -> None:
    conn.execute(
        "INSERT INTO utterance (segment_id, idx, kind, text) VALUES (?, ?, ?, ?)",
        (segment_id, idx, kind, text),
    )


def list_chapters(conn: sqlite3.Connection, volume_id: int) -> list[ChapterRow]:
    rows = conn.execute(
        "SELECT id, volume_id, ordinal, doc_path, title, token_estimate FROM chapter "
        "WHERE volume_id = ? ORDER BY ordinal",
        (volume_id,),
    ).fetchall()
    return [ChapterRow(**dict(r)) for r in rows]


def list_active_chapters(conn: sqlite3.Connection) -> list[ChapterRow]:
    """Every chapter of the volumes still in the library, by volume then reading order."""
    rows = conn.execute(
        "SELECT c.id, c.volume_id, c.ordinal, c.doc_path, c.title, c.token_estimate "
        "FROM chapter c JOIN volume v ON v.id = c.volume_id "
        "WHERE v.archived_at IS NULL ORDER BY c.volume_id, c.ordinal"
    ).fetchall()
    return [ChapterRow(**dict(r)) for r in rows]


def get_chapter(conn: sqlite3.Connection, chapter_id: int) -> ChapterRow:
    row = conn.execute(
        "SELECT id, volume_id, ordinal, doc_path, title, token_estimate FROM chapter WHERE id = ?",
        (chapter_id,),
    ).fetchone()
    return ChapterRow(**dict(_one(row, f"chương {chapter_id}")))


def list_scenes(conn: sqlite3.Connection, chapter_id: int) -> list[SceneRow]:
    rows = conn.execute(
        "SELECT id, chapter_id, ordinal, token_estimate FROM scene WHERE chapter_id = ? "
        "ORDER BY ordinal",
        (chapter_id,),
    ).fetchall()
    return [SceneRow(**dict(r)) for r in rows]


def get_scene(conn: sqlite3.Connection, scene_id: int) -> SceneRow:
    row = conn.execute(
        "SELECT id, chapter_id, ordinal, token_estimate FROM scene WHERE id = ?", (scene_id,)
    ).fetchone()
    return SceneRow(**dict(_one(row, f"cảnh {scene_id}")))


_SEGMENT_SELECT = (
    "SELECT id, volume_id, chapter_id, scene_id, ordinal, doc_path, doc_index, kind, "
    "source_text, plain_text, source_hash FROM segment "
)


def list_segments(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None = None,
    chapter_id: int | None = None,
    scene_id: int | None = None,
) -> list[SegmentRow]:
    if scene_id is not None:
        sql, arg = _SEGMENT_SELECT + "WHERE scene_id = ? ORDER BY chapter_id, ordinal", scene_id
    elif chapter_id is not None:
        sql, arg = _SEGMENT_SELECT + "WHERE chapter_id = ? ORDER BY chapter_id, ordinal", chapter_id
    elif volume_id is not None:
        sql, arg = _SEGMENT_SELECT + "WHERE volume_id = ? ORDER BY chapter_id, ordinal", volume_id
    else:
        raise ValueError("list_segments needs volume_id, chapter_id or scene_id")
    rows = conn.execute(sql, (arg,)).fetchall()
    return [SegmentRow(**dict(r)) for r in rows]


def get_segments(conn: sqlite3.Connection, segment_ids: Sequence[int]) -> list[SegmentRow]:
    """Some lines by id, in reading order; unknown ids are left out."""
    rows = conn.execute(
        _SEGMENT_SELECT
        + "WHERE id IN (SELECT value FROM json_each(?)) ORDER BY chapter_id, ordinal",
        (json.dumps(list(segment_ids)),),
    ).fetchall()
    return [SegmentRow(**dict(r)) for r in rows]


def get_segment(conn: sqlite3.Connection, segment_id: int) -> SegmentRow:
    row = conn.execute(_SEGMENT_SELECT + "WHERE id = ?", (segment_id,)).fetchone()
    return SegmentRow(**dict(_one(row, f"đoạn {segment_id}")))


def list_utterances(conn: sqlite3.Connection, segment_ids: Sequence[int]) -> list[UtteranceRow]:
    rows = conn.execute(
        "SELECT segment_id, idx, kind, text FROM utterance "
        "WHERE segment_id IN (SELECT value FROM json_each(?)) ORDER BY segment_id, idx",
        (_ids(segment_ids),),
    ).fetchall()
    return [UtteranceRow(**dict(r)) for r in rows]


def _ids(ids: Iterable[int]) -> str:
    """A JSON array bound as one parameter and expanded with json_each() for IN lists."""
    return json.dumps([int(i) for i in ids])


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
        (_ids(segment_ids),),
    ).fetchall()
    return {int(r["segment_id"]): TranslationRow(**dict(r)) for r in rows}


def locked_segment_ids(conn: sqlite3.Connection, *, volume_id: int) -> set[int]:
    rows = conn.execute(
        "SELECT t.segment_id FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.human_locked = 1",
        (volume_id,),
    ).fetchall()
    return {int(r["segment_id"]) for r in rows}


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


def nfc(text: str) -> str:
    """Precomposed Vietnamese: decomposed marks (some IMEs, pasted text, model output) slip past
    the font cmap check, glossary/QA matching and find-and-replace."""
    return unicodedata.normalize("NFC", text)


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


class HandEditRow(_Row):
    segment_id: int
    volume_id: int
    source_hash: str
    plain_text: str
    text: str  # the reader's text
    machine_text: str | None  # the model's text they replaced (None = never translated by one)


class MachineLineRow(_Row):
    segment_id: int
    plain_text: str
    text: str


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


def flag_stale(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> None:
    """Mark machine text that a re-translation is to replace or failed to (out of date)."""
    conn.execute(
        "UPDATE translation SET flag = 'stale' WHERE human_locked = 0 "
        "AND segment_id IN (SELECT value FROM json_each(?))",
        (_ids(segment_ids),),
    )


def count_stale(conn: sqlite3.Connection, volume_id: int) -> int:
    """Segments of a volume still carrying text a re-translation was to replace."""
    row = conn.execute(
        "SELECT COUNT(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.flag = 'stale'",
        (volume_id,),
    ).fetchone()
    return int(row[0])


def set_human_translation(conn: sqlite3.Connection, *, segment_id: int, text: str) -> None:
    """Hand edit: lock the segment and remember the text for the same source across volumes."""
    text = nfc(text)
    with transaction(conn):
        seg = get_segment(conn, segment_id)
        series_id = int(
            _one(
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


def replace_unlocked_text(conn: sqlite3.Connection, *, segment_id: int, text: str) -> None:
    """A find/replace on a line that is not locked: the text changes, the line stays as it was
    (origin, model, unlocked, so a later run may translate it again). The new text is also the
    new base for replacement rules, so applying them does not undo the replace."""
    text = nfc(text)
    with transaction(conn):
        row = _one(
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
        conn.execute(
            "DELETE FROM human_override WHERE source_hash = ? AND series_id = "
            "(SELECT series_id FROM volume WHERE id = ?)",
            (seg.source_hash, seg.volume_id),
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
                "model = NULL, human_locked = 1, locked_at = excluded.locked_at, raw_text = NULL "
                "WHERE translation.human_locked = 0",
                (r["segment_id"], r["text"]),
            )
    return len(rows)


def clear_machine_translations(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> int:
    """Forget machine output (e.g. before a re-translation); locked rows are never touched."""
    with transaction(conn):
        cur = conn.execute(
            "DELETE FROM translation WHERE human_locked = 0 "
            "AND segment_id IN (SELECT value FROM json_each(?))",
            (_ids(segment_ids),),
        )
    return cur.rowcount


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


# ------------------------------------------------------------------ cache
def cache_key(*, source_text: str, prompt_version: str, model: str, context_hash: str) -> str:
    payload = "\x1f".join((source_text, prompt_version, model, context_hash))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def cache_get(conn: sqlite3.Connection, key: str) -> CacheEntry | None:
    row = conn.execute(
        "SELECT cache_key, text, notes, model FROM translation_cache WHERE cache_key = ?", (key,)
    ).fetchone()
    return CacheEntry(**dict(row)) if row is not None else None


def cache_put(
    conn: sqlite3.Connection, *, key: str, text: str, notes: str, model: str | None
) -> None:
    conn.execute(
        "INSERT INTO translation_cache (cache_key, text, notes, model) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (cache_key) DO UPDATE SET text = excluded.text, notes = excluded.notes",
        (key, text, notes, model),
    )


def cache_clear(conn: sqlite3.Connection) -> int:
    # The cache holds machine text only, so clearing it can never touch a hand edit.
    return conn.execute("DELETE FROM translation_cache").rowcount


# ------------------------------------------------------------------ LLM usage / events
def record_llm_call(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None,
    purpose: str,
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_hit_tokens: int = 0,
    cache_miss_tokens: int = 0,
    reasoning_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: int = 0,
    error: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO llm_call (volume_id, purpose, provider, model, input_tokens, output_tokens, "
        "cache_hit_tokens, cache_miss_tokens, reasoning_tokens, cost_usd, latency_ms, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            volume_id,
            purpose,
            provider,
            model,
            input_tokens,
            output_tokens,
            cache_hit_tokens,
            cache_miss_tokens,
            reasoning_tokens,
            cost_usd,
            latency_ms,
            error,
        ),
    )


class ChapterProgress(_Row):
    chapter_id: int
    segments: int
    translated: int  # as volume_progress counts it: a --dry-run's echo is not translated
    open_issues: int = 0


def chapter_progress(conn: sqlite3.Connection, volume_id: int) -> list[ChapterProgress]:
    """Lines, translated lines, and open QA issues per chapter, counted in SQL."""
    rows = conn.execute(
        "SELECT s.chapter_id AS chapter_id, COUNT(*) AS segments, "
        "COALESCE(SUM(t.segment_id IS NOT NULL AND (t.human_locked = 1 OR t.model IS NOT ?)), 0) "
        "AS translated, COALESCE(SUM(COALESCE(q.cnt, 0)), 0) AS open_issues "
        "FROM segment s LEFT JOIN translation t ON t.segment_id = s.id "
        "LEFT JOIN (SELECT segment_id, COUNT(*) AS cnt FROM qa_issue "
        "WHERE volume_id = ? AND resolved = 0 AND severity != 'dev' AND segment_id IS NOT NULL "
        "GROUP BY segment_id) q ON q.segment_id = s.id "
        "WHERE s.volume_id = ? GROUP BY s.chapter_id ORDER BY s.chapter_id",
        (DRY_RUN_MODEL, volume_id, volume_id),
    ).fetchall()
    return [ChapterProgress(**dict(r)) for r in rows]


def volume_progress(conn: sqlite3.Connection, volume_id: int) -> tuple[int, int, int]:
    """(segments, translated, open non-dev QA issues) by counting in SQL, without loading rows.

    A --dry-run's echo is the English source, so it does not count as translated."""
    total = conn.execute(
        "SELECT COUNT(*) FROM segment WHERE volume_id = ?", (volume_id,)
    ).fetchone()
    done = conn.execute(
        "SELECT COUNT(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND (t.human_locked = 1 OR t.model IS NOT ?)",
        (volume_id, DRY_RUN_MODEL),
    ).fetchone()
    issues = conn.execute(
        "SELECT COUNT(*) FROM qa_issue WHERE volume_id = ? AND resolved = 0 AND severity != 'dev'",
        (volume_id,),
    ).fetchone()
    return int(total[0]), int(done[0]), int(issues[0])


class AttemptRow(_Row):
    id: int
    segment_id: int
    text: str
    origin: str
    model: str | None
    created_at: str


def list_attempts(conn: sqlite3.Connection, segment_id: int) -> list[AttemptRow]:
    """Valid texts ever written for a segment, newest first (the append-only history)."""
    rows = conn.execute(
        "SELECT id, segment_id, text, origin, model, created_at FROM translation_attempt "
        "WHERE segment_id = ? AND valid = 1 ORDER BY id DESC",
        (segment_id,),
    ).fetchall()
    return [AttemptRow(**dict(r)) for r in rows]


def get_attempt(conn: sqlite3.Connection, segment_id: int, attempt_id: int) -> AttemptRow:
    """One valid attempt of that segment; anything else is NotFoundError."""
    row = conn.execute(
        "SELECT id, segment_id, text, origin, model, created_at FROM translation_attempt "
        "WHERE id = ? AND segment_id = ? AND valid = 1",
        (attempt_id, segment_id),
    ).fetchone()
    return AttemptRow(**dict(_one(row, f"lần dịch {attempt_id}")))


def call_groups(conn: sqlite3.Connection, volume_id: int) -> list[CallGroup]:
    """LLM calls of a volume grouped by purpose and model, costliest first."""
    rows = conn.execute(
        "SELECT purpose, model, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens, "
        "SUM(output_tokens) AS output_tokens, SUM(cost_usd) AS cost_usd, "
        "SUM(error IS NOT NULL) AS errors FROM llm_call WHERE volume_id = ? "
        "GROUP BY purpose, model ORDER BY cost_usd DESC, purpose",
        (volume_id,),
    ).fetchall()
    return [CallGroup(**dict(r)) for r in rows]


def failed_calls(conn: sqlite3.Connection, volume_id: int, limit: int = 50) -> list[CallRow]:
    rows = conn.execute(
        "SELECT id, created_at, purpose, model, cost_usd, latency_ms, error FROM llm_call "
        "WHERE volume_id = ? AND error IS NOT NULL ORDER BY id DESC LIMIT ?",
        (volume_id, limit),
    ).fetchall()
    return [CallRow(**dict(r)) for r in rows]


def volume_cost(conn: sqlite3.Connection, volume_id: int | None = None) -> CostSummary:
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
        "COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens, "
        "COALESCE(SUM(cache_miss_tokens), 0) AS cache_miss_tokens, "
        "COALESCE(SUM(cost_usd), 0) AS cost_usd FROM llm_call "
        "WHERE ? IS NULL OR volume_id = ?",
        (volume_id, volume_id),
    ).fetchone()
    return CostSummary(**dict(row))


def cost_by_purpose(conn: sqlite3.Connection, volume_id: int) -> dict[str, float]:
    """USD spent on a volume per call purpose (``prescan.map``, ``translate.scene``…)."""
    rows = conn.execute(
        "SELECT purpose, COALESCE(SUM(cost_usd), 0) FROM llm_call WHERE volume_id = ? "
        "GROUP BY purpose ORDER BY purpose",
        (volume_id,),
    ).fetchall()
    return {str(r[0]): float(r[1]) for r in rows}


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


class EventRow(_Row):
    id: int
    volume_id: int | None
    kind: str
    payload: dict[str, Any]
    created_at: str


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
    return _event_row(_one(row.fetchone(), f"sự kiện {event_id}"))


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


# A scratch copy of the database is named so; :func:`reset_chapter_in_copy` refuses any other.
SCRATCH_SUFFIX = ".scratch.db"


def reset_chapter_in_copy(conn: sqlite3.Connection, chapter_id: int) -> None:
    """Make a chapter untranslated again, hand edits included, in a scratch COPY of the
    database (a model comparison translates it there from nothing).

    This is the one place that drops ``human_locked`` text, so it checks which file it is
    writing: the real database is refused before anything is touched.
    """
    files = [str(r["file"]) for r in conn.execute("PRAGMA database_list") if r["name"] == "main"]
    if not files or not files[0].endswith(SCRATCH_SUFFIX):
        raise StoreError("chỉ được xoá bản dịch trong bản sao tạm của cơ sở dữ liệu")
    with transaction(conn):
        # Unlock first: the triggers refuse to delete a locked row (they guard the real DB).
        conn.execute(
            "UPDATE translation SET human_locked = 0 "
            "WHERE segment_id IN (SELECT id FROM segment WHERE chapter_id = ?)",
            (chapter_id,),
        )
        conn.execute(
            "DELETE FROM translation "
            "WHERE segment_id IN (SELECT id FROM segment WHERE chapter_id = ?)",
            (chapter_id,),
        )
        conn.execute(
            "DELETE FROM scene_turn WHERE scene_id IN (SELECT id FROM scene WHERE chapter_id = ?)",
            (chapter_id,),
        )
        # cache_key omits the provider name: clear cached rows in the scratch copy so comparing
        # two providers with the same model id (or a model already used on this volume) translates
        # fresh instead of serving the other side's output at $0.
        conn.execute("DELETE FROM translation_cache")


def list_events(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> list[dict[str, Any]]:
    """Payloads of every event of ``kind`` for a volume, oldest first."""
    rows = conn.execute(
        "SELECT payload FROM event WHERE volume_id = ? AND kind = ? ORDER BY id",
        (volume_id, kind),
    ).fetchall()
    return [json.loads(r["payload"]) for r in rows]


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


def save_snapshot(conn: sqlite3.Connection, *, series_id: int, digest: str, data: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO bible_snapshot (hash, series_id, data) VALUES (?, ?, ?)",
        (digest, series_id, data),
    )


def load_snapshot(conn: sqlite3.Connection, digest: str) -> str:
    row = conn.execute("SELECT data FROM bible_snapshot WHERE hash = ?", (digest,)).fetchone()
    return str(_one(row, f"bản lưu sổ tay {digest}")["data"])


# ------------------------------------------------------------------ phase 1 / phase 2 checkpoints
def get_prescan(
    conn: sqlite3.Connection, *, volume_id: int, stage: str, chapter_id: int = 0
) -> str | None:
    row = conn.execute(
        "SELECT data FROM prescan_result WHERE volume_id = ? AND stage = ? AND chapter_id = ?",
        (volume_id, stage, chapter_id),
    ).fetchone()
    return str(row["data"]) if row is not None else None


def put_prescan(
    conn: sqlite3.Connection, *, volume_id: int, stage: str, data: str, chapter_id: int = 0
) -> None:
    conn.execute(
        "INSERT INTO prescan_result (volume_id, stage, chapter_id, data) VALUES (?, ?, ?, ?) "
        "ON CONFLICT (volume_id, stage, chapter_id) DO UPDATE SET data = excluded.data",
        (volume_id, stage, chapter_id, data),
    )


def carry_prescan(
    conn: sqlite3.Connection, *, from_volume: int, to_volume: int, chapters: Mapping[int, int]
) -> None:
    """Copy Phase 1 checkpoints to a reimported volume: the volume-wide ones (cast list) and
    those of the chapters in ``chapters`` (old id → new id, chapters whose text is unchanged)."""
    rows = conn.execute(
        "SELECT stage, chapter_id, data FROM prescan_result WHERE volume_id = ?", (from_volume,)
    ).fetchall()
    for r in rows:
        old_ch = int(r["chapter_id"])
        new_ch = 0 if old_ch == 0 else chapters.get(old_ch)
        if new_ch is not None:
            put_prescan(
                conn, volume_id=to_volume, stage=r["stage"], chapter_id=new_ch, data=r["data"]
            )


def clear_prescan(conn: sqlite3.Connection, *, volume_id: int) -> None:
    conn.execute("DELETE FROM prescan_result WHERE volume_id = ?", (volume_id,))


def get_scene_turns(conn: sqlite3.Connection, scene_ids: Sequence[int]) -> dict[int, SceneTurnRow]:
    rows = conn.execute(
        "SELECT scene_id, request, response, snapshot_hash, model FROM scene_turn "
        "WHERE scene_id IN (SELECT value FROM json_each(?))",
        (_ids(scene_ids),),
    ).fetchall()
    return {int(r["scene_id"]): SceneTurnRow(**dict(r)) for r in rows}


def put_scene_turn(
    conn: sqlite3.Connection,
    *,
    scene_id: int,
    request: str,
    response: str,
    snapshot_hash: str,
    model: str,
) -> None:
    conn.execute(
        "INSERT INTO scene_turn (scene_id, request, response, snapshot_hash, model) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT (scene_id) DO UPDATE SET request = excluded.request, "
        "response = excluded.response, snapshot_hash = excluded.snapshot_hash, "
        "model = excluded.model, created_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')",
        (scene_id, request, response, snapshot_hash, model),
    )


def delete_scene_turns(conn: sqlite3.Connection, scene_ids: Sequence[int]) -> None:
    conn.execute(
        "DELETE FROM scene_turn WHERE scene_id IN (SELECT value FROM json_each(?))",
        (_ids(scene_ids),),
    )


# ------------------------------------------------------------------ QA inbox
def qa_rules_off(conn: sqlite3.Connection, series_id: int) -> frozenset[str]:
    """QA check codes the reader switched off for this series."""
    rows = conn.execute("SELECT code FROM qa_rule_off WHERE series_id = ?", (series_id,))
    return frozenset(str(r["code"]) for r in rows)


def set_qa_rule(conn: sqlite3.Connection, series_id: int, code: str, *, on: bool) -> None:
    if on:
        conn.execute("DELETE FROM qa_rule_off WHERE series_id = ? AND code = ?", (series_id, code))
    else:
        conn.execute(
            "INSERT OR IGNORE INTO qa_rule_off (series_id, code) VALUES (?, ?)", (series_id, code)
        )


def replace_qa_issues(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    issues: Iterable[tuple[int | None, str, str, str]],
    segment_ids: Sequence[int] | None = None,
    checked: Mapping[int, str] | None = None,
) -> int:
    """Swap the open issues of a volume (or of some segments) for a fresh QA run's findings.

    ``checked`` maps segment id → the translation text QA looked at; without it the current text
    is read. A finding the user dismissed on that same text is not inserted again.
    """
    count = 0
    with transaction(conn):
        if segment_ids is None:
            conn.execute("DELETE FROM qa_issue WHERE volume_id = ? AND resolved = 0", (volume_id,))
        else:
            conn.execute(
                "DELETE FROM qa_issue WHERE resolved = 0 "
                "AND segment_id IN (SELECT value FROM json_each(?))",
                (_ids(segment_ids),),
            )
        for segment_id, severity, code, message in issues:
            if checked is not None and segment_id is not None and segment_id in checked:
                text: str | None = checked[segment_id]
            else:
                text = _translation_text(conn, segment_id)
            fp = _qa_fingerprint(segment_id, code, message, text)
            if fp is not None:
                dismissed = conn.execute(
                    "SELECT 1 FROM qa_issue "
                    "WHERE volume_id = ? AND fingerprint = ? AND resolved = 1",
                    (volume_id, fp),
                ).fetchone()
                if dismissed is not None:
                    continue  # the user already dismissed this exact finding on this exact text
            conn.execute(
                "INSERT INTO qa_issue "
                "(volume_id, segment_id, severity, code, message, fingerprint) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (volume_id, segment_id, severity, code, message, fp),
            )
            count += 1
    return count


def _translation_text(conn: sqlite3.Connection, segment_id: int | None) -> str | None:
    if segment_id is None:
        return None
    row = conn.execute(
        "SELECT text FROM translation WHERE segment_id = ?", (segment_id,)
    ).fetchone()
    return str(row["text"]) if row is not None else None


def _qa_fingerprint(
    segment_id: int | None, code: str, message: str, text: str | None
) -> str | None:
    """Identity of a finding on one translation text; a new text makes it a new finding.

    None (never suppressed) without a translation: dismissing "untranslated" must not hide the
    segment again after a later re-translation fails and leaves it in English.
    """
    if segment_id is None:
        # Volume-level audits (glossary_drift, bible_suspect): stay dismissed until message changes.
        return hashlib.sha256("\x1f".join(("vol", code, message)).encode()).hexdigest()[:32]
    if text is None:
        return None
    parts = (str(segment_id), code, message, text)
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


_ISSUE_ORDER = (
    "ORDER BY CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, segment_id"
)


def list_qa_issues(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    include_resolved: bool = False,
    segment_ids: Sequence[int] | None = None,
) -> list[QaIssueRow]:
    """A volume's issues (open ones unless ``include_resolved``); ``segment_ids`` narrows them
    to some lines without reading the rest."""
    ids = None if segment_ids is None else json.dumps(list(segment_ids))
    rows = conn.execute(
        "SELECT id, volume_id, segment_id, severity, code, message, resolved, created_at "
        "FROM qa_issue WHERE volume_id = ? AND (? OR resolved = 0) "
        "AND (? IS NULL OR segment_id IN (SELECT value FROM json_each(?))) " + _ISSUE_ORDER,
        (volume_id, int(include_resolved), ids, ids),
    ).fetchall()
    return [QaIssueRow(**dict(r)) for r in rows]


def get_qa_issue(conn: sqlite3.Connection, issue_id: int) -> QaIssueRow:
    row = conn.execute(
        "SELECT id, volume_id, segment_id, severity, code, message, resolved, created_at "
        "FROM qa_issue WHERE id = ?",
        (issue_id,),
    ).fetchone()
    return QaIssueRow(**dict(_one(row, f"lỗi QA {issue_id}")))


def _last_event_id(conn: sqlite3.Connection, volume_id: int, kind: str) -> int:
    row = conn.execute(
        "SELECT MAX(id) FROM event WHERE volume_id = ? AND kind = ?", (volume_id, kind)
    ).fetchone()
    return int(row[0] or 0)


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
    approved = _last_event_id(conn, volume_id, "bible.approved")
    changed = max(_last_event_id(conn, volume_id, kind) for kind in REVIEW_EVENTS)
    return approved > 0 and approved > changed


# A notebook change waits, per volume, for its scenes to be redone. Kept as events so the offer
# outlives the page and the app; a volume's own rows, since each volume is redone by itself.
BIBLE_CHANGED = "bible.changed"  # {"characters": ids, "running": see note_bible_change}
BIBLE_REDONE = "bible.redone"  # {"characters": ids, "upto": last event id it covers}
_READ_AHEAD_FIRST = ("pipeline", "sample", "series-queue")  # jobs that start with Phase 1


def note_bible_change(conn: sqlite3.Connection, volume_id: int, characters: Sequence[str]) -> None:
    """Remember characters whose scenes no longer match the notebook, and whether a job that may
    hold the old notebook is writing (``running``)."""
    if not characters:
        return
    row = conn.execute(
        "SELECT kind FROM job WHERE volume_id = ? AND status = 'running' LIMIT 1", (volume_id,)
    ).fetchone()
    # A job that is still reading ahead opens the notebook for translating only afterwards.
    reading = row is not None and (
        row["kind"] == "prescan"
        or (row["kind"] in _READ_AHEAD_FIRST and not phase1_done(conn, volume_id))
    )
    add_event(
        conn,
        volume_id=volume_id,
        kind=BIBLE_CHANGED,
        payload={"characters": list(characters), "running": row is not None and not reading},
    )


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
    rows = conn.execute(
        "SELECT id, kind, payload, created_at FROM event "
        "WHERE volume_id = ? AND kind IN (?, ?) ORDER BY id",
        (volume_id, BIBLE_CHANGED, BIBLE_REDONE),
    ).fetchall()
    changed: dict[str, int] = {}
    redone: dict[str, int] = {}
    for row in rows:
        payload = json.loads(row["payload"])
        if row["kind"] == BIBLE_REDONE:
            for cid in payload["characters"]:
                redone[cid] = max(redone.get(cid, 0), int(payload["upto"]))
        elif payload["running"] or (oldest is not None and oldest <= row["created_at"]):
            changed.update(dict.fromkeys(payload["characters"], int(row["id"])))
    return sorted(cid for cid, at in changed.items() if at > redone.get(cid, 0))


def phase1_done(conn: sqlite3.Connection, volume_id: int) -> bool:
    return _last_event_id(conn, volume_id, "prescan.done") > 0


def prescan_done(
    conn: sqlite3.Connection, volume_id: int, *, dry_run: bool
) -> dict[str, Any] | None:
    """The latest Phase 1 result; one a --dry-run wrote does not count for a real run."""
    done = latest_event(conn, volume_id=volume_id, kind="prescan.done")
    if done is not None and done.get("dry_run") and not dry_run:
        return None
    return done


def filter_qa_issues(
    issues: Sequence[QaIssueRow],
    segments: Mapping[int, SegmentRow],
    *,
    severity: str = "",
    code: str = "",
    chapter_id: int | None = None,
) -> list[QaIssueRow]:
    """Open issues narrowed by severity, code and chapter (an empty value means any)."""
    out = []
    for i in issues:
        seg = segments.get(i.segment_id) if i.segment_id is not None else None
        if severity and i.severity != severity:
            continue
        if code and i.code != code:
            continue
        if chapter_id is not None and (seg is None or seg.chapter_id != chapter_id):
            continue
        out.append(i)
    return out


def resolve_qa_issue(conn: sqlite3.Connection, issue_id: int) -> None:
    row = conn.execute(
        "SELECT segment_id, code, message, fingerprint FROM qa_issue WHERE id = ?", (issue_id,)
    ).fetchone()
    if row is None:
        return
    fp = row["fingerprint"]
    if fp is None:  # stored before migration 0003: anchor the dismissal on the current text
        seg = row["segment_id"]
        fp = _qa_fingerprint(seg, row["code"], row["message"], _translation_text(conn, seg))
    conn.execute("UPDATE qa_issue SET resolved = 1, fingerprint = ? WHERE id = ?", (fp, issue_id))


# ------------------------------------------------------------------ jobs
_JOB_SELECT = (
    "SELECT id, volume_id, kind, status, progress, message, started_at, finished_at, outcome, "
    "outcome_data FROM job "
)


def _job(row: sqlite3.Row) -> JobRow:
    return JobRow(**{**dict(row), "outcome_data": json.loads(row["outcome_data"])})


def start_job(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> int:
    return _rowid(
        conn.execute("INSERT INTO job (volume_id, kind) VALUES (?, ?)", (volume_id, kind))
    )


def update_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    progress: float | None = None,
    message: str | None = None,
    status: str | None = None,
    outcome: str | None = None,
    outcome_data: Mapping[str, int | str] | None = None,
) -> None:
    # One transaction: the SSE watcher must never see a finished outcome on a 'running' row.
    with transaction(conn):
        if outcome is not None:
            conn.execute(
                "UPDATE job SET outcome = ?, outcome_data = ? WHERE id = ?",
                (outcome, json.dumps(dict(outcome_data or {}), ensure_ascii=False), job_id),
            )
        if progress is not None:
            conn.execute("UPDATE job SET progress = ? WHERE id = ?", (progress, job_id))
        if message is not None:
            conn.execute("UPDATE job SET message = ? WHERE id = ?", (message, job_id))
        if status is not None:
            conn.execute(
                "UPDATE job SET status = ?, finished_at = CASE WHEN ? = 'running' THEN NULL "
                "ELSE strftime('%Y-%m-%dT%H:%M:%fZ', 'now') END WHERE id = ?",
                (status, status, job_id),
            )


def get_job(conn: sqlite3.Connection, job_id: int) -> JobRow:
    row = conn.execute(_JOB_SELECT + "WHERE id = ?", (job_id,)).fetchone()
    return _job(_one(row, f"việc {job_id}"))


def move_job(conn: sqlite3.Connection, job_id: int, volume_id: int) -> None:
    """Point a series job at the volume it works on now (ADR-0021)."""
    conn.execute("UPDATE job SET volume_id = ? WHERE id = ?", (volume_id, job_id))


def list_jobs(conn: sqlite3.Connection, *, volume_id: int, limit: int = 20) -> list[JobRow]:
    rows = conn.execute(
        _JOB_SELECT + "WHERE volume_id = ? ORDER BY id DESC LIMIT ?",
        (volume_id, limit),
    ).fetchall()
    return [_job(r) for r in rows]


def jobs_for_events(
    conn: sqlite3.Connection, *, after_id: int, ids: Sequence[int] = ()
) -> list[JobRow]:
    """Running jobs, jobs newer than ``after_id`` and the listed ones (SSE watcher)."""
    rows = conn.execute(
        _JOB_SELECT + "WHERE status = 'running' OR id > ? "
        "OR id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (after_id, json.dumps(list(ids))),
    ).fetchall()
    return [_job(r) for r in rows]


def running_jobs(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute("SELECT id FROM job WHERE status = 'running' ORDER BY id").fetchall()
    return [int(r["id"]) for r in rows]


def fail_stale_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Close a job left 'running' by a process that is gone; False when it had ended anyway."""
    done = conn.execute(
        "UPDATE job SET status = 'failed', message = 'interrupted', outcome = 'interrupted', "
        "outcome_data = '{}', finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
        "WHERE id = ? AND status = 'running'",
        (job_id,),
    )
    return done.rowcount > 0


# Another window's ask to stop a job; the process that runs the job reads it.
STOP_EVENT = "job.stop"


def request_stop(conn: sqlite3.Connection, job: JobRow) -> None:
    add_event(conn, kind=STOP_EVENT, volume_id=job.volume_id, payload={"job_id": job.id})


def stop_requested(conn: sqlite3.Connection, job_id: int, *, after_id: int) -> bool:
    events = events_after(conn, after_id=after_id, kind=STOP_EVENT)
    return any(e.payload.get("job_id") == job_id for e in events)


# ------------------------------------------------------------------ replacement rules
class RuleRow(_Row):
    """A post-translation replacement rule; ``series_id`` None = applies to every series."""

    id: int
    series_id: int | None
    ordinal: int
    pattern: str
    replacement: str
    is_regex: bool = False
    case_sensitive: bool = False
    enabled: bool = True
    note: str = ""


_RULE_SELECT = (
    "SELECT id, series_id, ordinal, pattern, replacement, is_regex, case_sensitive, enabled, note "
    "FROM replace_rule "
)


def list_rules(conn: sqlite3.Connection, *, series_id: int | None) -> list[RuleRow]:
    """Global rules then the series' own, each in their order (``series_id`` None: global only)."""
    rows = conn.execute(
        _RULE_SELECT + "WHERE series_id IS NULL OR series_id = ? "
        "ORDER BY series_id IS NOT NULL, ordinal, id",
        (series_id,),
    ).fetchall()
    return [RuleRow(**dict(r)) for r in rows]


def get_rule(conn: sqlite3.Connection, rule_id: int) -> RuleRow:
    row = conn.execute(_RULE_SELECT + "WHERE id = ?", (rule_id,)).fetchone()
    return RuleRow(**dict(_one(row, f"quy tắc {rule_id}")))


def insert_rule(
    conn: sqlite3.Connection,
    *,
    series_id: int | None,
    pattern: str,
    replacement: str,
    is_regex: bool = False,
    case_sensitive: bool = False,
    enabled: bool = True,
    note: str = "",
) -> int:
    """Append a rule at the end of its scope. Validate it first (``translate.rules.add_rule``)."""
    with transaction(conn):
        nxt = conn.execute(
            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM replace_rule WHERE series_id IS ?",
            (series_id,),
        ).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO replace_rule (series_id, ordinal, pattern, replacement, is_regex, "
            "case_sensitive, enabled, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                series_id,
                nxt,
                nfc(pattern),
                nfc(replacement),
                int(is_regex),
                int(case_sensitive),
                int(enabled),
                note,
            ),
        )
        return int(cur.lastrowid or 0)


def update_rule(conn: sqlite3.Connection, rule: RuleRow) -> None:
    """Rewrite every editable field of an existing rule (validate it first)."""
    with transaction(conn):
        changed = conn.execute(
            "UPDATE replace_rule SET ordinal = ?, pattern = ?, replacement = ?, is_regex = ?, "
            "case_sensitive = ?, enabled = ?, note = ? WHERE id = ?",
            (
                rule.ordinal,
                nfc(rule.pattern),
                nfc(rule.replacement),
                int(rule.is_regex),
                int(rule.case_sensitive),
                int(rule.enabled),
                rule.note,
                rule.id,
            ),
        ).rowcount
    if not changed:
        raise NotFoundError(f"quy tắc {rule.id}")


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> None:
    with transaction(conn):
        if not conn.execute("DELETE FROM replace_rule WHERE id = ?", (rule_id,)).rowcount:
            raise NotFoundError(f"quy tắc {rule_id}")


# ------------------------------------------------------------------ batch jobs (Phase 4)
class BatchJobRow(BaseModel):
    id: int
    volume_id: int | None
    provider: str
    model: str
    purpose: str
    remote_id: str
    status: str
    request_count: int
    completed_count: int
    error: str | None
    created_at: str
    updated_at: str


def create_batch_job(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None,
    provider: str,
    model: str,
    purpose: str,
    remote_id: str,
    request_count: int,
    status: str = "submitted",
) -> int:
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO batch_job "
            "(volume_id, provider, model, purpose, remote_id, status, request_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (volume_id, provider, model, purpose, remote_id, status, request_count),
        )
        return int(cur.lastrowid or 0)


def get_batch_job(conn: sqlite3.Connection, job_id: int) -> BatchJobRow:
    row = conn.execute("SELECT * FROM batch_job WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"batch job {job_id}")
    return BatchJobRow(**dict(row))


def update_batch_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    status: str,
    completed_count: int | None = None,
    error: str | None = None,
) -> None:
    with transaction(conn):
        if completed_count is not None:
            changed = conn.execute(
                "UPDATE batch_job SET status = ?, completed_count = ?, error = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
                (status, completed_count, error, job_id),
            ).rowcount
        else:
            changed = conn.execute(
                "UPDATE batch_job SET status = ?, error = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
                (status, error, job_id),
            ).rowcount
    if not changed:
        raise NotFoundError(f"batch job {job_id}")


def list_batch_jobs(
    conn: sqlite3.Connection, *, volume_id: int | None = None, status: str | None = None
) -> list[BatchJobRow]:
    clauses: list[str] = []
    params: list[object] = []
    if volume_id is not None:
        clauses.append("volume_id = ?")
        params.append(volume_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM batch_job {where} ORDER BY id DESC",
        params,
    ).fetchall()
    return [BatchJobRow(**dict(r)) for r in rows]
