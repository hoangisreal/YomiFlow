"""Non-blocking exclusive file lock that works on POSIX and Windows.

``fcntl`` does not exist on Windows (importing it crashed every module that imported
services there), so pick the OS primitive here. Both keep the property the volume
lock relies on: the OS drops the lock when the handle closes or the process dies, so a crash
never leaves a stale lock behind.
"""

import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import IO

# sys.platform (not os.name) so mypy type-checks only the branch for the platform it targets.
if sys.platform == "win32":
    import msvcrt

    def try_lock(fh: IO[bytes]) -> bool:
        """Take the lock or return False at once if another handle holds it."""
        fh.seek(0)
        try:
            # Lock one byte at offset 0; Windows allows locking past EOF on an empty file.
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True

    def unlock(fh: IO[bytes]) -> None:
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def try_lock(fh: IO[bytes]) -> bool:
        """Take the lock or return False at once if another handle holds it."""
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False
        return True

    def unlock(fh: IO[bytes]) -> None:
        fcntl.flock(fh, fcntl.LOCK_UN)


def open_lock_file(path: str | os.PathLike[str]) -> IO[bytes]:
    # Append mode: never truncate a file another handle may have locked (Windows refuses
    # to truncate locked regions). We only lock it, never write to it.
    return Path(path).open("ab")


@contextmanager
def held(path: str | os.PathLike[str], *, timeout: float, poll: float = 0.05) -> Iterator[None]:
    """Wait (up to ``timeout`` s, then TimeoutError) until the lock on ``path`` is ours.

    For short critical sections shared by processes and threads alike: each call opens its own
    handle, and both flock and msvcrt locks exclude other handles in the same process too.
    """
    fh = open_lock_file(path)
    try:
        deadline = time.monotonic() + timeout
        while not try_lock(fh):
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{path} stayed locked by another process for {timeout:.0f} s")
            time.sleep(poll)
        try:
            yield
        finally:
            unlock(fh)
    finally:
        fh.close()
