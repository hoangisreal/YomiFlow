"""The source text of a volume: chapters, scenes, segments, utterances."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence

from yomiflow.infra.store.repo.rows import (
    ChapterRow,
    SceneRow,
    SegmentRow,
    UtteranceRow,
    id_marks,
    one_row,
    rowid,
)


def add_chapter(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    ordinal: int,
    doc_path: str,
    title: str,
    token_estimate: int,
) -> int:
    return rowid(
        conn.execute(
            "INSERT INTO chapter (volume_id, ordinal, doc_path, title, token_estimate) "
            "VALUES (?, ?, ?, ?, ?)",
            (volume_id, ordinal, doc_path, title, token_estimate),
        )
    )


def add_scene(
    conn: sqlite3.Connection, *, chapter_id: int, ordinal: int, token_estimate: int
) -> int:
    return rowid(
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
    return rowid(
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
    return ChapterRow(**dict(one_row(row, f"chương {chapter_id}")))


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
    return SceneRow(**dict(one_row(row, f"cảnh {scene_id}")))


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


def translated_sources(conn: sqlite3.Connection, series_id: int, *, but_volume: int) -> list[str]:
    """Plain text of the translated lines in the other volumes of a series (no removed ones)."""
    rows = conn.execute(
        "SELECT s.plain_text FROM segment s JOIN volume v ON v.id = s.volume_id "
        "JOIN translation t ON t.segment_id = s.id "
        "WHERE v.series_id = ? AND v.id != ? AND v.archived_at IS NULL",
        (series_id, but_volume),
    )
    return [text for (text,) in rows]


def segment_texts(conn: sqlite3.Connection, volume_id: int) -> list[tuple[int, int, str]]:
    """(id, chapter id, plain text) of a volume's lines in reading order, for counting: a third
    of the time :func:`list_segments` takes."""
    rows = conn.execute(
        "SELECT id, chapter_id, plain_text FROM segment WHERE volume_id = ? "
        "ORDER BY chapter_id, ordinal",
        (volume_id,),
    ).fetchall()
    return [(r["id"], r["chapter_id"], r["plain_text"]) for r in rows]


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
    return SegmentRow(**dict(one_row(row, f"đoạn {segment_id}")))


def list_utterances(conn: sqlite3.Connection, segment_ids: Sequence[int]) -> list[UtteranceRow]:
    rows = conn.execute(
        "SELECT segment_id, idx, kind, text FROM utterance "
        "WHERE segment_id IN (SELECT value FROM json_each(?)) ORDER BY segment_id, idx",
        (id_marks(segment_ids),),
    ).fetchall()
    return [UtteranceRow(**dict(r)) for r in rows]
