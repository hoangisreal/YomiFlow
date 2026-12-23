"""Load/save the series bible and freeze snapshots in the store."""

import sqlite3

from yomiflow.content.bible.model import Bible, assign_codes
from yomiflow.infra.store import repo


def load_bible(conn: sqlite3.Connection, series_id: int) -> Bible:
    raw = repo.load_bible_json(conn, series_id)
    if raw is None:
        name = next((s.name for s in repo.list_series(conn) if s.id == series_id), "series")
        return Bible(series=name)
    return Bible.model_validate_json(raw)


def save_bible(conn: sqlite3.Connection, series_id: int, bible: Bible) -> None:
    assign_codes(bible)
    repo.save_bible_json(conn, series_id, bible.canonical_json())


def freeze(conn: sqlite3.Connection, series_id: int, bible: Bible) -> str:
    """Store an immutable copy for a translation run; returns its digest."""
    digest = bible.digest()
    repo.save_snapshot(conn, series_id=series_id, digest=digest, data=bible.canonical_json())
    return digest


def load_frozen(conn: sqlite3.Connection, digest: str) -> Bible:
    return Bible.model_validate_json(repo.load_snapshot(conn, digest))
