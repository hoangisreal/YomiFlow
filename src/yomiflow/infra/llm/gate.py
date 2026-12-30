"""How many requests one provider answers at a time (``max_parallel``)."""

from __future__ import annotations

import threading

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
