"""One running job per volume: the lock every paid or rewriting use case runs under. One queue
per series: its budget only counts what is already recorded."""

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
    busy = coded(
        StoreError(
            f"tập {volume_id} đang được một lượt chạy khác xử lý (dòng lệnh hoặc app); "
            "chờ nó xong hoặc dừng nó"
        ),
        "volume_busy",
        volume=volume_id,
    )
    with _file_lock(settings, f"volume-{volume_id}", busy):
        yield


@contextlib.contextmanager
def series_lock(settings: Settings, series_id: int) -> Iterator[None]:
    """One queue per series across processes. Two would work on different volumes, so no volume
    lock keeps them apart, and each could spend what the series' budget has left."""
    busy = coded(
        StoreError(
            "bộ truyện này đang được một hàng đợi khác dịch (dòng lệnh hoặc app); chờ nó xong "
            "hoặc dừng nó"
        ),
        "series_queue_busy",
    )
    with _file_lock(settings, f"series-{series_id}", busy):
        yield


@contextlib.contextmanager
def _file_lock(settings: Settings, name: str, busy: StoreError) -> Iterator[None]:
    lock_dir = settings.data_dir / "locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with filelock.open_lock_file(lock_dir / f"{name}.lock") as fh:
        if not filelock.try_lock(fh):
            raise busy
        try:
            yield
        finally:
            filelock.unlock(fh)


def _locked[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run a use case under :func:`volume_lock`; its args are ``(settings, volume_id, ...)``."""
    return _under(volume_lock, fn)


def series_locked[**P, R](fn: Callable[P, R]) -> Callable[P, R]:
    """Run a queue under :func:`series_lock`; its args are ``(settings, series_id, ...)``."""
    return _under(series_lock, fn)


def _under[**P, R](
    lock: Callable[[Settings, int], contextlib.AbstractContextManager[None]], fn: Callable[P, R]
) -> Callable[P, R]:
    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        settings, owner_id = args[0], args[1]
        assert isinstance(settings, Settings) and isinstance(owner_id, int)
        with lock(settings, owner_id):
            return fn(*args, **kwargs)

    return wrapper
