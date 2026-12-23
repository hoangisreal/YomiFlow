"""Typed store errors so callers can tell a lock refusal from a broken DB."""

import errno
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from yomiflow.shared.errors import coded


class StoreError(Exception):
    """Base class for store failures."""


class MigrationError(StoreError):
    """A migration file is missing, misnumbered, or failed to apply."""


class NotFoundError(StoreError):
    """A requested row does not exist."""


class AlreadyImportedError(StoreError):
    """The same source file is already a volume of the series.

    Carries the volume id so `run` can resume that volume instead of parsing the message.
    """

    def __init__(self, message: str, volume_id: int) -> None:
        super().__init__(message)
        self.volume_id = volume_id


class VolumeTakenError(StoreError):
    """The series already has an active volume with this number."""


class DiskFullError(StoreError):
    """The disk that holds the data folder has no room left."""


def is_disk_full(exc: BaseException) -> bool:
    """A full disk (or quota), reported by SQLite or the system, also behind a typed error."""
    cur: BaseException | None = exc
    while cur is not None:
        if isinstance(cur, sqlite3.Error) and (
            getattr(cur, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL
            or "database or disk is full" in str(cur)
        ):
            return True
        if isinstance(cur, OSError) and cur.errno in _NO_ROOM:
            return True
        cur = cur.__cause__
    return False


_NO_ROOM = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})


@contextmanager
def disk_full_named() -> Iterator[None]:
    """Turn a full disk met inside into one coded sentence instead of SQLite's English."""
    try:
        yield
    except (sqlite3.Error, OSError, StoreError) as exc:
        if isinstance(exc, DiskFullError) or not is_disk_full(exc):
            raise
        raise coded(
            DiskFullError(
                "ổ đĩa đã đầy nên không lưu thêm được: đã dừng và giữ phần đã lưu; hãy giải phóng "
                "dung lượng rồi chạy lại để làm tiếp"
            ),
            "disk_full",
        ) from exc


class HumanLockedError(StoreError):
    """A machine write targeted a translation the user edited by hand."""

    def __init__(self, segment_id: int) -> None:
        super().__init__(f"segment {segment_id} is human_locked")
        self.segment_id = segment_id
