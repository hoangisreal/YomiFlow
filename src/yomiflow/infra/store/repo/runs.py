"""What makes a stopped run resumable: answer cache, scene turns, Phase 1 results."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping, Sequence

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import StoreError
from yomiflow.infra.store.repo.rows import CacheEntry, SceneTurnRow, id_marks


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


def cache_forget(conn: sqlite3.Connection, *, segment_ids: Sequence[int]) -> int:
    """Drop the cached answers these lines were ever given, so that a model is asked again.

    By source text: a reimport gives lines new ids, and what they were answered hangs on the old
    ones. Another volume with the same line loses at most a cached answer, never its text."""
    return conn.execute(
        "DELETE FROM translation_cache WHERE cache_key IN (SELECT a.cache_key "
        "FROM segment mine JOIN segment same ON same.source_hash = mine.source_hash "
        "JOIN translation_attempt a ON a.segment_id = same.id WHERE a.cache_key IS NOT NULL "
        "AND mine.id IN (SELECT value FROM json_each(?)))",
        (id_marks(segment_ids),),
    ).rowcount


def cache_clear(conn: sqlite3.Connection) -> int:
    # The cache holds machine text only, so clearing it can never touch a hand edit.
    return conn.execute("DELETE FROM translation_cache").rowcount


# A scratch copy of the database is named so; :func:`reset_chapter_in_copy` refuses any other.
SCRATCH_SUFFIX = ".scratch.db"


def reset_chapter_in_copy(conn: sqlite3.Connection, chapter_id: int) -> None:
    """Make a chapter untranslated again, hand edits included, in a scratch COPY of the
    database (a model comparison translates it there from nothing).

    It drops ``human_locked`` text without asking, so it checks which file it is writing: the
    real database is refused before anything is touched.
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
        (id_marks(scene_ids),),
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
        (id_marks(scene_ids),),
    )
