"""Portable exclusive file lock: refused across processes, freed when the holder dies.

``import fcntl`` crashed every module that imports services on Windows; this runs
on the Windows/macOS CI matrix too.
"""

import subprocess
import sys
import time
from pathlib import Path

from yomiflow.infra.system import filelock

HOLDER = """
import sys, time
from yomiflow.infra.system import filelock
fh = filelock.open_lock_file(sys.argv[1])
assert filelock.try_lock(fh)
print("HELD", flush=True)
time.sleep(60)
"""


def _spawn_holder(path: Path) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == "HELD"
    return proc


def test_lock_is_exclusive_within_a_process(tmp_path: Path) -> None:
    path = tmp_path / "a.lock"
    with filelock.open_lock_file(path) as a, filelock.open_lock_file(path) as b:
        assert filelock.try_lock(a)
        assert not filelock.try_lock(b)
        filelock.unlock(a)
        assert filelock.try_lock(b)
        filelock.unlock(b)


def test_other_process_holds_then_dies(tmp_path: Path) -> None:
    path = tmp_path / "b.lock"
    proc = _spawn_holder(path)
    try:
        with filelock.open_lock_file(path) as fh:
            assert not filelock.try_lock(fh)
    finally:
        proc.kill()
        proc.wait(timeout=10)
    # A crash must never leave a stale lock: the OS releases it with the handle. Windows does
    # that a moment after the process is gone ("depends upon available system resources").
    deadline = time.monotonic() + 5
    with filelock.open_lock_file(path) as fh:
        while not filelock.try_lock(fh):
            assert time.monotonic() < deadline, "lock still held after its holder died"
            time.sleep(0.05)
        filelock.unlock(fh)
