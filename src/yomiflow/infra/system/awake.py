"""Keep the computer from sleeping while a job runs.

A book takes hours; a laptop that suspends half way drops every connection and the run fails
scene after scene. One inhibitor is held while any job (desktop app or long CLI command) runs,
using what the system already ships: ``systemd-inhibit`` on Linux, ``caffeinate`` on macOS,
``SetThreadExecutionState`` on Windows. Missing tools are not an error: the job runs anyway.
Only sleep is held off; the screen may still turn off.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

ENABLED = True  # tests switch it off: no real inhibitor per test
_lock = threading.Lock()
_holders = 0
_release: Callable[[], None] | None = None

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def _stop(proc: Any) -> Callable[[], None]:
    def release() -> None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    return release


def _spawn(argv: list[str]) -> Callable[[], None]:
    proc = subprocess.Popen(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    return _stop(proc)


def _windows() -> Callable[[], None]:
    import ctypes

    # The flag belongs to the thread that set it: one thread holds it until released.
    kernel = getattr(ctypes, "windll").kernel32  # noqa: B009 (only typed on Windows)
    done = threading.Event()

    def hold() -> None:
        kernel.SetThreadExecutionState(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED)
        done.wait()
        kernel.SetThreadExecutionState(_ES_CONTINUOUS)

    threading.Thread(target=hold, name="keep-awake", daemon=True).start()
    return done.set


def _inhibit(reason: str) -> Callable[[], None] | None:
    if sys.platform == "win32":
        return _windows()
    if sys.platform == "darwin":
        exe = shutil.which("caffeinate")
        # -w: let go by itself should this process die without releasing.
        return _spawn([exe, "-i", "-w", str(os.getpid())]) if exe else None
    exe = shutil.which("systemd-inhibit")
    if exe is None:
        return None
    return _spawn(
        [
            exe,
            "--what=sleep:idle",
            "--who=YomiFlow",
            f"--why={reason}",
            "--mode=block",
            # Not "sleep infinity": that would hold the lock forever should YomiFlow be killed
            # (the desktop shell kills its sidecar); tail exits with this process.
            "tail",
            f"--pid={os.getpid()}",
            "-f",
            "/dev/null",
        ]
    )


@contextmanager
def keep_awake(reason: str) -> Iterator[None]:
    """Hold off system sleep until every ``keep_awake`` block has ended."""
    global _holders, _release
    with _lock:
        _holders += 1
        if _holders == 1 and ENABLED:
            try:
                _release = _inhibit(reason)
            except OSError as exc:
                logger.info("cannot keep the computer awake: %s", exc)
                _release = None
    try:
        yield
    finally:
        with _lock:
            _holders -= 1
            if _holders == 0 and _release is not None:
                release, _release = _release, None
                try:
                    release()
                except OSError as exc:
                    logger.debug("keep-awake release: %s", exc)
