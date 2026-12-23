"""Job rows as SSE events."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.usecases import services


class JobEvent(BaseModel):
    """One SSE ``job`` event: the job row plus what its volume has cost so far."""

    job: repo.JobRow
    volume_cost_usd: float
    volume_cost: repo.CostSummary


class RouteEvent(BaseModel):
    """One SSE ``route`` event: a job's model route changed (by the user or an account error)."""

    volume_id: int
    reason: str  # "user" | "account_error"
    model: str  # model translating from now on
    route: list[str]
    at: str


class JobWatcher:
    """Turns job rows into change events for ``/api/v1/events``.

    Polls the DB, so jobs from every thread (and another process on the same DB) show up. The
    first poll is a snapshot — every running job plus the ``SNAPSHOT`` latest ones — so a
    client that (re)connects learns of a job that finished while it was away; later polls
    report new jobs and every change of a running one. Events carry the full row: a client
    applies them idempotently.
    """

    SNAPSHOT = 20

    def __init__(self, db_path: Path) -> None:
        self._conn = connect(db_path)
        row = self._conn.execute("SELECT COALESCE(MAX(id), 0) FROM job").fetchone()
        self._after: int = max(0, row[0] - self.SNAPSHOT)
        self._seen: dict[int, repo.JobRow] = {}
        self._event_after = repo.last_event_id(self._conn)

    def poll(self) -> list[JobEvent]:
        rows = repo.jobs_for_events(self._conn, after_id=self._after, ids=list(self._seen))
        changed = [r for r in rows if self._seen.get(r.id) != r]
        # Only running jobs are asked for again; a finished one has had its last event.
        self._after = max([self._after, *(r.id for r in rows)])
        self._seen = {r.id: r for r in rows if r.status == "running"}
        costs = {v: repo.volume_cost(self._conn, v) for v in {r.volume_id for r in changed}}
        return [
            JobEvent(
                job=r,
                volume_cost_usd=costs[r.volume_id].cost_usd,
                volume_cost=costs[r.volume_id],
            )
            for r in changed
        ]

    def poll_routes(self) -> list[RouteEvent]:
        """Model switches applied since the last call (no snapshot: GET .../route has it)."""
        rows = repo.events_after(self._conn, after_id=self._event_after, kind=services.ROUTE_EVENT)
        if rows:
            self._event_after = rows[-1].id
        return [
            RouteEvent(
                volume_id=r.volume_id or 0,
                reason=r.payload.get("reason", ""),
                model=r.payload.get("model", ""),
                route=list(r.payload.get("route", [])),
                at=r.created_at,
            )
            for r in rows
        ]

    def close(self) -> None:
        self._conn.close()
