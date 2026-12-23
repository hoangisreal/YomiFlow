"""Series and volumes: create, look up, archive, and what a reimport carries over."""

from __future__ import annotations

import sqlite3
import unicodedata

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.infra.store.repo.events import add_event, latest_event
from yomiflow.infra.store.repo.rows import SeriesRow, VolumeRow, one_row, rowid
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import EVENT_KIND as SOURCE_LANG_EVENT


def find_series(conn: sqlite3.Connection, name: str) -> SeriesRow | None:
    """The series a person typed: exact name first, then ignoring case and NFC/NFD."""
    wanted = unicodedata.normalize("NFC", name).casefold()
    names = list_series(conn)
    return next((s for s in names if s.name == name), None) or next(
        (s for s in names if unicodedata.normalize("NFC", s.name).casefold() == wanted), None
    )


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
        return rowid(conn.execute("INSERT INTO series (name) VALUES (?)", (name,)))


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
    return SeriesRow(**dict(one_row(row, f"bộ truyện {series_id}")))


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
    return rowid(
        conn.execute(
            "INSERT INTO volume (series_id, ordinal, title, source_path, source_sha256, "
            "pipeline_version) VALUES (?, ?, ?, ?, ?, ?)",
            (series_id, ordinal, title, source_path, source_sha256, pipeline_version),
        )
    )


def get_volume(conn: sqlite3.Connection, volume_id: int) -> VolumeRow:
    row = conn.execute(_VOLUME_SELECT + " WHERE v.id = ?", (volume_id,)).fetchone()
    return VolumeRow(**dict(one_row(row, f"tập {volume_id}")))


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


def set_volume_pipeline(conn: sqlite3.Connection, volume_id: int, version: int) -> None:
    conn.execute("UPDATE volume SET pipeline_version = ? WHERE id = ?", (version, volume_id))
