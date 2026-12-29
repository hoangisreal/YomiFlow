"""Series and volumes: create, look up, archive, and what a reimport carries over."""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Sequence
from pathlib import PureWindowsPath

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


def series_named(conn: sqlite3.Connection, name: str) -> list[SeriesRow]:
    """Every series whose name looks the same, ignoring case and NFC/NFD."""
    wanted = unicodedata.normalize("NFC", name).casefold()
    return [
        s for s in list_series(conn) if unicodedata.normalize("NFC", s.name).casefold() == wanted
    ]


def rename_series(conn: sqlite3.Connection, series_id: int, name: str) -> None:
    conn.execute("UPDATE series SET name = ? WHERE id = ?", (name, series_id))


def set_series_positions(conn: sqlite3.Connection, series_ids: Sequence[int]) -> None:
    """Shelf order: these series first, in this order; the others lose their place."""
    conn.execute("UPDATE series SET position = NULL WHERE position IS NOT NULL")
    conn.executemany(
        "UPDATE series SET position = ? WHERE id = ?",
        [(at, sid) for at, sid in enumerate(series_ids, start=1)],
    )


def series_positions(conn: sqlite3.Connection) -> dict[int, int]:
    """Place on the shelf by series id, for the series that have one."""
    rows = conn.execute("SELECT id, position FROM series WHERE position IS NOT NULL").fetchall()
    return {int(r["id"]): int(r["position"]) for r in rows}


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


def place_volumes(conn: sqlite3.Connection, places: Sequence[tuple[int, int, int, str]]) -> None:
    """Set (volume id, series id, number, title) of several volumes at once.

    Through numbers nobody has, as the unique (series, number) is checked row by row: two
    volumes that swap numbers would collide halfway. Archived volumes use ``-id``.
    """
    conn.executemany(
        "UPDATE volume SET ordinal = -1000000000 - id WHERE id = ?", [(p[0],) for p in places]
    )
    conn.executemany(
        "UPDATE volume SET series_id = ?, ordinal = ?, title = ? WHERE id = ?",
        [(sid, ordinal, title, vid) for vid, sid, ordinal, title in places],
    )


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
    """A volume (active or archived) keeps its book in this file of the library.

    By file name, as ``source_file`` finds it: the stored path is the one of the import, and the
    library may have moved since. The name is a digest, so no other book has it."""
    name = PureWindowsPath(source_path).name  # splits at "/" too
    rows = conn.execute("SELECT source_path FROM volume")
    return any(PureWindowsPath(r["source_path"]).name == name for r in rows)


def archive_volume(conn: sqlite3.Connection, volume_id: int) -> None:
    """Hide a replaced volume, intact; its number is freed (ordinal → -id) for the new one."""
    conn.execute(
        "UPDATE volume SET archived_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), ordinal = -id "
        "WHERE id = ?",
        (volume_id,),
    )


def set_volume_pipeline(conn: sqlite3.Connection, volume_id: int, version: int) -> None:
    conn.execute("UPDATE volume SET pipeline_version = ? WHERE id = ?", (version, volume_id))
