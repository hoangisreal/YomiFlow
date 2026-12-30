"""Open the SQLite DB and apply numbered SQL migrations."""

import filecmp
import logging
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from importlib import resources
from pathlib import Path

from yomiflow.infra.store.errors import MigrationError
from yomiflow.infra.system import filelock
from yomiflow.shared.errors import coded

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
    #
    # After a crash the first connection also cuts the -shm file to zero. Windows frees a killed
    # process's locks before its memory maps and refuses the cut meanwhile; SQLite reports that as
    # "disk I/O error" (winHandleTruncate, still so in 3.55). Nothing was written: trying again is
    # safe, and a disk that really fails still raises in the end.
    for attempt in range(WAL_ATTEMPTS):
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as exc:
            still_mapped = getattr(exc, "sqlite_errorcode", 0) == sqlite3.SQLITE_IOERR_TRUNCATE
            passing = still_mapped or "locked" in str(exc)
            if not passing or attempt == WAL_ATTEMPTS - 1:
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
        conn.execute("COMMIT")
    except BaseException:
        # A full disk makes SQLite roll back by itself: a second ROLLBACK would only replace the
        # real error. A COMMIT that failed can leave it open, and later writes would join it.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _migrations() -> list[tuple[int, str, str]]:
    found: list[tuple[int, str, str]] = []
    for entry in (resources.files("yomiflow.infra.store") / "migrations").iterdir():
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

    Never overwrites: a backup that already exists is what you restore from. ``dest`` appears
    only once the copy is whole and on disk.
    """
    target = Path(dest)
    if target.exists():
        raise FileExistsError(f"{target} đã có, không ghi đè bản sao lưu")
    return _write_backup(conn, target)


def _write_backup(conn: sqlite3.Connection, target: Path) -> Path:
    """Copy to a temporary name, then rename: a crash or a full disk leaves no half backup."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{secrets.token_hex(4)}.tmp")
    try:
        # Create private before SQLite opens it so backups never start world-readable (0o644).
        with suppress(OSError):  # Windows ACLs, or a file system without modes
            os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        copy = sqlite3.connect(tmp)
        try:
            conn.backup(copy)
        finally:
            copy.close()
        _private(tmp)
        with tmp.open("rb+") as fh:  # writable: Windows cannot flush a read-only handle
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        _remove_partial(tmp)
        raise
    _sync_folder(target.parent)
    return target


def _remove_partial(tmp: Path) -> None:
    for name in (tmp, *(Path(f"{tmp}{side}") for side in ("-journal", "-wal", "-shm"))):
        try:
            name.unlink(missing_ok=True)
        except OSError as exc:  # keep the error that broke the copy
            logger.warning("không xóa được bản sao lưu dở %s: %s", name, exc)


def _sync_folder(folder: Path) -> None:
    """Make the rename itself survive a power cut (POSIX; Windows cannot open a folder)."""
    with suppress(OSError):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _usable_backup(path: Path, version: int) -> bool:
    """A whole, readable database of the schema ``version``. Copies written before backups were
    renamed into place can be cut off midway. One that cannot be opened now (locked, no access)
    may still be good: it counts as usable, so that it is never written over."""
    try:
        with closing(sqlite3.connect(path)) as conn:
            if int(conn.execute("PRAGMA user_version").fetchone()[0]) != version:
                return False
            return str(conn.execute("PRAGMA quick_check").fetchone()[0]) == "ok"
    except sqlite3.DatabaseError as exc:
        logger.warning("bản sao lưu %s không đọc được: %s", path, exc)
        return isinstance(exc, sqlite3.OperationalError)


def _backup_name(base: str, number: int) -> Path:
    return Path(f"{base}.bak" if number <= 1 else f"{base}.{number}.bak")


def _backup_numbers(base: str) -> Iterator[int]:
    name = re.compile(re.escape(Path(base).name) + r"(?:\.(\d+))?\.bak")
    for file in Path(base).parent.iterdir():
        if match := name.fullmatch(file.name):
            yield int(match[1] or 1)


def _same_bytes(one: Path, other: Path) -> bool:
    try:
        return filecmp.cmp(one, other, shallow=False)
    except OSError:  # cannot be read now: keep both
        return False


def _backup_before_migration(
    conn: sqlite3.Connection, file: str, current: int, latest: int
) -> None:
    """Hand edits live in this file: keep a copy before a schema change touches it.

    An earlier copy never stands in for this one: a reader who restored it and went on working
    has newer lines (#186). The new copy is dropped only when it is the same, byte for byte, so
    a migration that fails at every start does not add one each time.
    """
    base = f"{file}.pre-migration-v{current}-to-v{latest}"
    # Copies killed midway; no one else writes here while we hold the migration lock.
    for left in Path(file).parent.iterdir():
        if left.name.startswith(f"{Path(base).name}.") and left.name.endswith(".tmp"):
            _remove_partial(left)
    # The highest number is the newest copy, also when the reader moved an earlier one away.
    newest = max(_backup_numbers(base), default=0)
    earlier = _backup_name(base, newest)
    if newest and not _usable_backup(earlier, current):
        logger.warning("bản sao lưu %s không dùng được, sao lưu lại", earlier)
        _write_backup(conn, earlier)
        return
    target = _backup_name(base, newest + 1)
    _write_backup(conn, target)
    if newest and _same_bytes(earlier, target):
        with suppress(OSError):  # held by a scanner (Windows): one copy too many does no harm
            target.unlink()
        return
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
