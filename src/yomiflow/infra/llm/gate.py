"""How many requests one provider answers at a time (``max_parallel``)."""

from __future__ import annotations

import contextlib
import threading
from contextlib import AbstractContextManager

_gates: dict[tuple[str, int], threading.BoundedSemaphore] = {}
_lock = threading.Lock()


def shared_gate(name: str, limit: int | None) -> AbstractContextManager[object]:
    """What a request to the provider ``name`` goes through; ``None`` lets all through. Every job
    and runner of this process shares it: a plan's quota is per account, a local server has one
    machine. Another limit is another gate: settings change only while no job runs."""
    if limit is None:
        return contextlib.nullcontext()
    with _lock:
        return _gates.setdefault((name, limit), threading.BoundedSemaphore(limit))
