"""One thread pool for every step that asks a model many things at once."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait

logger = logging.getLogger(__name__)


def run_pool[T](
    work: Callable[[T], None],
    items: Sequence[T],
    *,
    workers: int,
    halt: Callable[[], None],
    first_alone: bool = False,
) -> None:
    """Run ``work`` over ``items`` in parallel and raise the first error, in the order of items.

    An error ends the run: no further item is started. ``work`` keeps to itself what only its own
    item suffers from.

    Ctrl-C calls ``halt``, which must keep the runners from sending anything more
    (``LLMRunner.stop_calls``) and end every other wait inside ``work``. The replies on their way
    are then waited for, since they are paid for and ``work`` saves them.

    ``first_alone``: finish one item before the others start, so that they find the prompt they
    share in the vendor's cache.
    """
    if first_alone and len(items) > 1:
        run_pool(work, items[:1], workers=1, halt=halt)
        items = items[1:]
    idle = threading.Condition()
    broken = threading.Event()
    busy = 0

    def tracked(item: T) -> None:
        nonlocal busy
        with idle:
            busy += 1
        try:
            if not broken.is_set():
                work(item)
        except BaseException:
            broken.set()
            raise
        finally:
            with idle:
                busy -= 1
                idle.notify_all()

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        try:
            futures = [pool.submit(tracked, item) for item in items]
            # Short waits: Windows delivers Ctrl-C to the main thread only between them.
            while wait(futures, timeout=0.5).not_done:
                pass
        except KeyboardInterrupt:
            broken.set()
            halt()
            logger.warning(
                "đang dừng ngay: không gọi model thêm lần nào, chỉ chờ các câu trả lời đang về"
            )
            pool.shutdown(wait=False, cancel_futures=True)
            # Leaving the pool is not enough to wait for the calls in flight: it forgets a
            # thread that Ctrl-C caught while it was being started.
            with idle:
                while busy:
                    idle.wait(0.5)
            raise
    for future in futures:
        future.result()
