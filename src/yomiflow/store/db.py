"""Open the SQLite DB and apply numbered SQL migrations."""

import logging
import os
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from importlib import resources
from pathlib import Path

from yomiflow import filelock
from yomiflow.errors import coded
from yomiflow.store.errors import MigrationError

logger = logging.getLogger(__name__)
# A migration plus the backup before it; a big library may take a while to copy.
MIGRATE_LOCK_TIMEOUT_S = 300.0
WAL_ATTEMPTS = 20

_MIGRATION_RE = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (and migrate) a DB. Each thread must open its own connection."""
    # isolation_level=None: we issue BEGIN/COMMIT ourselves, so a migration and its
    # user_version bump commit atomically and lock checks run in one write transaction.
    fresh = str(path) != ":memory:" and not Path(path).exists()
    if fresh:
        # Created private before SQLite opens it: the -wal/-shm files copy its mode when made.
        with suppress(OSError):  # no folder yet, Windows: sqlite3 reports it its own way
            os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    conn = sqlite3.connect(path, isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Both PRAGMAs are silently ignored inside a transaction, so they run before any BEGIN.
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        _wal(conn)
        migrate(conn)
        if fresh:
            _private(Path(path))
    except BaseException:
        conn.close()  # e.g. a refused newer schema: do not keep the files open (Windows)
        raise
    return conn


def _private(path: Path) -> None:
    """A new database is this user's only (-wal/-shm files copy the database's mode)."""
    with suppress(OSError):  # Windows ACLs, or a file system without modes
        path.chmod(0o600)


def _wal(conn: sqlite3.Connection) -> None:
    # Switching a new database to WAL fails at once (no busy wait) while another connection
    # switches it too, e.g. the app and the CLI opening a brand-new data folder together.
    for attempt in range(WAL_ATTEMPTS):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or attempt == WAL_ATTEMPTS - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    # IMMEDIATE takes the write lock up front so check-then-write on human_locked can't race.
    if conn.in_transaction:  # nested use joins the outer transaction
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def _migrations() -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []
    for entry in (resources.files("yomiflow.store") / "migrations").iterdir():
        match = _MIGRATION_RE.match(entry.name)
        if match is not None:
            found.append((int(match.group(1)), entry.name, entry.read_text(encoding="utf-8")))
    found.sort()
    versions = [version for version, _, _ in found]
    if versions != list(range(1, len(versions) + 1)):
        raise MigrationError(f"migration numbers must be 1..N without gaps: {versions}")
    return found


def backup_db(conn: sqlite3.Connection, dest: Path | str) -> Path:
    """Consistent copy of the open database (sqlite backup API, safe while others write).

    Never overwrites: a backup that already exists is what you restore from.
    """
    target = Path(dest)
    if target.exists():
        raise FileExistsError(f"{target} đã có, không ghi đè bản sao lưu")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Create private before SQLite opens it so backups never start world-readable (0o644).
    try:
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    except FileExistsError as exc:
        raise FileExistsError(f"{target} đã có, không ghi đè bản sao lưu") from exc
    except OSError:  # Windows ACLs, or a file system without modes
        pass
    copy = sqlite3.connect(target)
    try:
        conn.backup(copy)
    finally:
        copy.close()
    _private(target)
    return target


def _backup_before_migration(
    conn: sqlite3.Connection, file: str, current: int, latest: int
) -> None:
    """Hand edits live in this file: keep a copy before a schema change touches it."""
    target = Path(f"{file}.pre-migration-v{current}-to-v{latest}.bak")
    if not target.exists():
        backup_db(conn, target)
        logger.warning(
            "đã sao lưu cơ sở dữ liệu vào %s trước khi nâng cấp v%d -> v%d", target, current, latest
        )


def _known_version(conn: sqlite3.Connection, latest: int) -> int:
    current = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if current > latest:
        # An older app on a newer schema could write rows the newer code misreads.
        raise coded(
            MigrationError(
                f"cơ sở dữ liệu này (schema v{current}) do một bản YomiFlow mới hơn ghi; bản này "
                f"chỉ biết tới v{latest}. Hãy cập nhật YomiFlow, hoặc khôi phục một bản sao "
                ".pre-migration-*.bak."
            ),
            "db_too_new",
            schema=current,
            known=latest,
        )
    return current


def migrate(conn: sqlite3.Connection) -> int:
    migrations = _migrations()
    latest = migrations[-1][0]
    current = _known_version(conn, latest)
    if current == latest:
        return current
    row = conn.execute("PRAGMA database_list").fetchone()
    file = row["file"] if row is not None else ""
    if not file:  # in-memory: no other connection can see it
        return _apply(conn, migrations, current)
    # The sidecar and the CLI may both open the DB first after an upgrade: one migrates (and
    # backs up), the other waits and then finds the work done.
    try:
        with filelock.held(f"{file}.migrate.lock", timeout=MIGRATE_LOCK_TIMEOUT_S):
            current = _known_version(conn, latest)  # a newer app may have migrated meanwhile
            if 0 < current < latest:  # a fresh database has nothing to protect
                _backup_before_migration(conn, file, current, latest)
            return _apply(conn, migrations, current)
    except TimeoutError as exc:
        raise MigrationError(str(exc)) from exc


def _apply(conn: sqlite3.Connection, migrations: list[tuple[int, str, str]], current: int) -> int:
    for version, name, sql in migrations:
        if version <= current:
            continue
        logger.info("applying migration %s", name)
        script = "\n".join(("BEGIN;", sql, f"PRAGMA user_version = {version};", "COMMIT;"))
        try:
            conn.executescript(script)
        except sqlite3.Error as exc:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(f"{name} failed: {exc}") from exc
        current = version
    return current


@contextmanager
def open_db(path: Path | str) -> Iterator[sqlite3.Connection]:
    """Connection that is closed on exit (``sqlite3.Connection``'s own ``with`` does not close)."""
    conn = connect(path)
    try:
        yield conn
    finally:
        conn.close()
