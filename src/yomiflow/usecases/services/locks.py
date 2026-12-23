"""One running job per volume: the lock every paid or rewriting use case runs under."""

from __future__ import annotations

import contextlib
import functools
from collections.abc import Callable, Iterator

from yomiflow.infra.store.errors import StoreError
from yomiflow.infra.system import filelock
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings


@contextlib.contextmanager
def volume_lock(settings: Settings, volume_id: int) -> Iterator[None]:
    """One running job per volume across processes: an OS file lock, not memory.

    The web job registry only knows its own process; a CLI run on the same volume would pay
    for the same scenes twice. The OS releases the lock if the process dies, so a crash
    never leaves a stale lock. Non-blocking: a second holder is refused, not queued.
    """
    lock_dir = settings.data_dir / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with filelock.open_lock_file(lock_dir / f"volume-{volume_id}.lock") as fh:
        if not filelock.try_lock(fh):
            raise coded(
                StoreError(
                    f"tập {volume_id} đang được một lượt chạy khác xử lý (dòng lệnh hoặc app); "
                    "chờ nó xong hoặc dừng nó"
                ),
                "volume_busy",
                volume=volume_id,
            )
        try:
            yield
        finally:
            filelock.unlock(fh)


def _locked[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run a use case under :func:`volume_lock`; its args are ``(settings, volume_id, ...)``."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        settings, volume_id = args[0], args[1]
        assert isinstance(settings, Settings) and isinstance(volume_id, int)
        with volume_lock(settings, volume_id):
            return fn(*args, **kwargs)

    return wrapper
