"""How many requests one provider answers at a time (``max_parallel``)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from yomiflow.infra.llm.errors import RateLimitError
from yomiflow.shared.errors import Cancelled

_gates: dict[tuple[str, int], threading.BoundedSemaphore] = {}
_lock = threading.Lock()


def shared_gate(name: str, limit: int | None) -> threading.BoundedSemaphore | None:
    """What a request to the provider ``name`` goes through; ``None`` lets all through. Every job
    and runner of this process shares it: a plan's quota is per account, a local server has one
    machine. Another limit is another gate: settings change only while no job runs.

    ``LLMRunner`` waits at it, not the adapter: a stop reaches a call that waits there, and one
    that is not sent yet is not taken for one the vendor bills."""
    if limit is None:
        return None
    with _lock:
        return _gates.setdefault((name, limit), threading.BoundedSemaphore(limit))


class AdaptiveGate:
    """Additional job-local ceiling. Never replaces the account semaphore."""

    def __init__(self, maximum: int) -> None:
        if maximum < 1:
            raise ValueError("maximum must be positive")
        self.maximum = maximum
        self.limit = maximum
        self._active = 0
        self._successes = 0
        self._condition = threading.Condition()

    @contextmanager
    def turn(self, stopped: Callable[[], bool]) -> Iterator[None]:
        with self._condition:
            while self._active >= self.limit:
                if stopped():
                    raise Cancelled
                self._condition.wait(0.1)
                if stopped():
                    raise Cancelled
            self._active += 1
        try:
            yield
        except RateLimitError:
            with self._condition:
                self.limit = max(1, self.limit // 2)
                self._successes = 0
            raise
        else:
            with self._condition:
                self._successes += 1
                if self._successes >= max(4, self.limit * 2):
                    self.limit = min(self.maximum, self.limit + 1)
                    self._successes = 0
        finally:
            with self._condition:
                self._active -= 1
                self._condition.notify_all()
