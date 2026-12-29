"""One thread pool for every step that asks a model many things at once."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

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
    are then waited for, so that ``work`` can save what is paid for.

    ``first_alone``: finish one item before the others start, so that they find the prompt they
    share in the vendor's cache.
    """
    if first_alone and len(items) > 1:
        run_pool(work, items[:1], workers=1, halt=halt)
        items = items[1:]
    if not items:
        return
    broken = threading.Event()
    count = threading.Lock()  # only the workers take it
    busy, left = 0, len(items)
    finished = threading.Lock()
    finished.acquire()

    def tracked(item: T) -> None:
        nonlocal busy, left
        with count:
            busy += 1
        try:
            if not broken.is_set():
                work(item)
        except BaseException:
            broken.set()
            raise
        finally:
            with count:
                busy -= 1
                left -= 1
                if not left:
                    finished.release()

    # Ctrl-C lands between any two steps of the main thread, also inside the Python code of
    # futures.wait() or a Condition, which then never gives back the locks it took and the workers
    # hang on them. So the main thread waits on a plain lock and a number only.
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        try:
            futures = [pool.submit(tracked, item) for item in items]
            # Short waits: Windows delivers Ctrl-C to the main thread only between them.
            while not finished.acquire(timeout=0.5):
                pass
        except KeyboardInterrupt:
            broken.set()  # the items still queued end at once
            halt()
            logger.warning(
                "đang dừng ngay: không gọi model thêm lần nào, chỉ chờ các câu trả lời đang về"
            )
            # Leaving the pool is not enough to wait for the calls in flight: it forgets a
            # thread that Ctrl-C caught while it was being started.
            while busy:
                time.sleep(0.05)
            raise
    for future in futures:
        future.result()
