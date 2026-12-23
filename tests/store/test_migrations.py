"""SQLite migrations from every historical schema version v1..head, locking, WAL and rollback."""

from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path
from typing import Any

import pytest

from yomiflow.infra.store import db, repo
from yomiflow.infra.store.errors import MigrationError


def _all_migrations() -> list[tuple[int, str, str]]:
    return db._migrations()


def _db_at_version(path: Path, version: int) -> None:
    raw = sqlite3.connect(path)
    folder = resources.files("yomiflow.infra.store") / "migrations"
    for v, name, _sql in _all_migrations():
        if v <= version:
            raw.executescript((folder / name).read_text(encoding="utf-8"))
    raw.execute(f"PRAGMA user_version = {version}")
    raw.commit()
    raw.close()


@pytest.mark.parametrize("start_version", [1, 2, 3, 4, 5, 6, 7, 8])
def test_upgrade_from_every_historical_schema_version_to_head(
    tmp_path: Path, start_version: int
) -> None:
    """Every historical schema version upgrades cleanly to head with a pre-migration backup."""
    latest = _all_migrations()[-1][0]
    path = tmp_path / f"v{start_version}.db"
    _db_at_version(path, start_version)

    # Seed a series row in the old schema to verify existing data survives every upgrade.
    raw = sqlite3.connect(path)
    raw.execute("INSERT INTO series(name) VALUES ('Seeded')")
    raw.commit()
    raw.close()

    with db.open_db(path) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == latest
        rows = conn.execute("SELECT name FROM series").fetchall()
        assert [r[0] for r in rows] == ["Seeded"]
        # Sanity-check writing through repo after upgrade.
        vid = repo.create_volume(
            conn,
            series_id=1,
            ordinal=1,
            title="After Upgrade",
            source_path="book.epub",
            source_sha256="abc",
        )
        assert repo.get_volume(conn, vid).title == "After Upgrade"

    backup = tmp_path / f"v{start_version}.db.pre-migration-v{start_version}-to-v{latest}.bak"
    assert backup.is_file()


def test_in_memory_database_migrates_without_filelock() -> None:
    latest = _all_migrations()[-1][0]
    with db.open_db(":memory:") as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == latest


def test_nested_transaction_joins_outer_and_rolls_back_on_error(tmp_path: Path) -> None:
    with db.open_db(tmp_path / "tx.db") as conn:
        with db.transaction(conn):
            conn.execute("INSERT INTO series(name) VALUES ('Outer')")
            with db.transaction(conn):
                conn.execute("INSERT INTO series(name) VALUES ('Inner')")
        assert conn.execute("SELECT COUNT(*) FROM series").fetchone()[0] == 2

        with pytest.raises(RuntimeError, match="boom"), db.transaction(conn):
            conn.execute("INSERT INTO series(name) VALUES ('RolledBack')")
            raise RuntimeError("boom")
        assert conn.execute("SELECT COUNT(*) FROM series").fetchone()[0] == 2


def test_wal_retries_on_transient_lock_and_raises_other_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    class _FlakyConn:
        def execute(self, sql: str) -> None:
            nonlocal calls
            calls += 1
            if calls < 3:
                raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("yomiflow.infra.store.db.time.sleep", lambda _s: None)
    db._wal(_FlakyConn())  # type: ignore[arg-type]
    assert calls == 3

    class _BrokenConn:
        def execute(self, sql: str) -> None:
            raise sqlite3.OperationalError("disk I/O error")

    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        db._wal(_BrokenConn())  # type: ignore[arg-type]


def test_wal_waits_for_windows_to_let_go_of_a_killed_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first connection after a crash cuts the -shm file, which Windows refuses while the dead
    process still has it mapped (tests/web/test_job_owner.py meets the real thing now and then)."""
    refusals = 2

    class _MappedConn:
        def execute(self, sql: str) -> None:
            nonlocal refusals
            if refusals > 0:
                refusals -= 1
                err = sqlite3.OperationalError("disk I/O error")
                err.sqlite_errorcode = sqlite3.SQLITE_IOERR_TRUNCATE
                raise err

    monkeypatch.setattr("yomiflow.infra.store.db.time.sleep", lambda _s: None)
    db._wal(_MappedConn())  # type: ignore[arg-type]
    assert refusals == 0

    refusals = db.WAL_ATTEMPTS  # a disk that really fails still says so
    with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
        db._wal(_MappedConn())  # type: ignore[arg-type]


def test_migration_failures_lock_timeout_gap_check_and_backup_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Bad SQL in a migration rolls back and raises MigrationError.
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        with pytest.raises(MigrationError, match=r"9999_bad\.sql failed"):
            db._apply(conn, [(1, "9999_bad.sql", "CREATE TABLE broken (;")], 0)
    finally:
        conn.close()

    # Gap in migration numbering raises MigrationError.
    class _FakeFile:
        def __init__(self, name: str) -> None:
            self.name = name

        def read_text(self, encoding: str = "utf-8") -> str:
            return ""

    class _FakeDir:
        def iterdir(self) -> list[_FakeFile]:
            return [_FakeFile("0001_a.sql"), _FakeFile("0003_gap.sql")]

    class _FakeRoot:
        def __truediv__(self, _other: str) -> _FakeDir:
            return _FakeDir()

    monkeypatch.setattr("yomiflow.infra.store.db.resources.files", lambda _pkg: _FakeRoot())
    with pytest.raises(MigrationError, match="without gaps"):
        db._migrations()
    monkeypatch.undo()

    # Lock timeout during migrate raises MigrationError.
    path = tmp_path / "locked.db"
    _db_at_version(path, 1)
    raw = sqlite3.connect(path, isolation_level=None)
    raw.row_factory = sqlite3.Row
    try:

        def timed_out(*_a: Any, **_k: Any) -> Any:
            raise TimeoutError("busy")

        monkeypatch.setattr("yomiflow.infra.store.db.filelock.held", timed_out)
        with pytest.raises(MigrationError, match="busy"):
            db.migrate(raw)
        monkeypatch.undo()
    finally:
        raw.close()

    # backup_db refuses to overwrite an existing backup file.
    with db.open_db(tmp_path / "b.db") as c:
        existing = tmp_path / "snap.bak"
        existing.write_bytes(b"keep")
        with pytest.raises(FileExistsError):
            db.backup_db(c, existing)
