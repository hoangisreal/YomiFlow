"""Jobs of the app and batch jobs waiting at a provider."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.infra.store.repo.events import add_event, events_after
from yomiflow.infra.store.repo.rows import BatchJobRow, JobLogRow, JobRow, one_row, rowid

# ------------------------------------------------------------------ jobs
_JOB_SELECT = (
    "SELECT id, volume_id, kind, status, progress, message, started_at, finished_at, outcome, "
    "outcome_data FROM job "
)
_JOB_LOG_SELECT = "SELECT id, job_id, at, progress, message FROM job_log "
JOB_LOG_KEEP = 1_000  # newest lines kept per job; old history is bounded


def _job(row: sqlite3.Row) -> JobRow:
    return JobRow(**{**dict(row), "outcome_data": json.loads(row["outcome_data"])})


def _job_log(row: sqlite3.Row) -> JobLogRow:
    return JobLogRow(**dict(row))


def start_job(conn: sqlite3.Connection, *, volume_id: int, kind: str) -> int:
    return rowid(conn.execute("INSERT INTO job (volume_id, kind) VALUES (?, ?)", (volume_id, kind)))


def _append_job_log(conn: sqlite3.Connection, job_id: int, progress: float, message: str) -> None:
    """Append one progress line, keeping only the newest bounded history for this job."""
    conn.execute(
        "INSERT INTO job_log (job_id, progress, message) VALUES (?, ?, ?)",
        (job_id, progress, message),
    )
    conn.execute(
        "DELETE FROM job_log WHERE job_id = ? AND id <= ("
        "SELECT id FROM job_log WHERE job_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
        (job_id, job_id, JOB_LOG_KEEP),
    )


def update_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    progress: float | None = None,
    message: str | None = None,
    status: str | None = None,
    outcome: str | None = None,
    outcome_data: Mapping[str, int | str] | None = None,
    log: bool = False,
) -> None:
    # One transaction: the SSE watcher must never see a finished outcome on a 'running' row.
    with transaction(conn):
        if outcome is not None:
            conn.execute(
                "UPDATE job SET outcome = ?, outcome_data = ? WHERE id = ?",
                (outcome, json.dumps(dict(outcome_data or {}), ensure_ascii=False), job_id),
            )
        if progress is not None:
            conn.execute("UPDATE job SET progress = ? WHERE id = ?", (progress, job_id))
        if message is not None:
            conn.execute("UPDATE job SET message = ? WHERE id = ?", (message, job_id))
        if status is not None:
            conn.execute(
                "UPDATE job SET status = ?, finished_at = CASE WHEN ? = 'running' THEN NULL "
                "ELSE strftime('%Y-%m-%dT%H:%M:%fZ', 'now') END WHERE id = ?",
                (status, status, job_id),
            )
        if log:
            row = conn.execute(
                "SELECT progress, message FROM job WHERE id = ?", (job_id,)
            ).fetchone()
            if row is not None:
                _append_job_log(conn, job_id, float(row["progress"]), str(row["message"]))


def list_job_log(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    before_id: int | None = None,
    limit: int = 200,
) -> tuple[list[JobLogRow], bool]:
    """Newest ``limit`` lines of a job (oldest first) and whether older lines exist."""
    where = "WHERE job_id = ?" if before_id is None else "WHERE job_id = ? AND id < ?"
    params: tuple[int, ...] = (job_id,) if before_id is None else (job_id, before_id)
    rows = conn.execute(
        _JOB_LOG_SELECT + where + " ORDER BY id DESC LIMIT ?", (*params, limit + 1)
    ).fetchall()
    has_more = len(rows) > limit
    return [_job_log(r) for r in reversed(rows[:limit])], has_more


def get_job(conn: sqlite3.Connection, job_id: int) -> JobRow:
    row = conn.execute(_JOB_SELECT + "WHERE id = ?", (job_id,)).fetchone()
    return _job(one_row(row, f"việc {job_id}"))


def move_job(conn: sqlite3.Connection, job_id: int, volume_id: int) -> None:
    """Point a series job at the volume it works on now (ADR-0021)."""
    conn.execute("UPDATE job SET volume_id = ? WHERE id = ?", (volume_id, job_id))


def list_jobs(conn: sqlite3.Connection, *, volume_id: int, limit: int = 20) -> list[JobRow]:
    rows = conn.execute(
        _JOB_SELECT + "WHERE volume_id = ? ORDER BY id DESC LIMIT ?",
        (volume_id, limit),
    ).fetchall()
    return [_job(r) for r in rows]


def job_page(
    conn: sqlite3.Connection, *, before_id: int | None = None, limit: int = 50
) -> tuple[list[JobRow], bool]:
    """Jobs of every volume, newest first, and whether older ones exist."""
    rows = conn.execute(
        _JOB_SELECT + "WHERE ? IS NULL OR id < ? ORDER BY id DESC LIMIT ?",
        (before_id, before_id, limit + 1),
    ).fetchall()
    return [_job(r) for r in rows[:limit]], len(rows) > limit


def jobs_for_events(
    conn: sqlite3.Connection, *, after_id: int, ids: Sequence[int] = ()
) -> list[JobRow]:
    """Running jobs, jobs newer than ``after_id`` and the listed ones (SSE watcher)."""
    rows = conn.execute(
        _JOB_SELECT + "WHERE status = 'running' OR id > ? "
        "OR id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (after_id, json.dumps(list(ids))),
    ).fetchall()
    return [_job(r) for r in rows]


def running_jobs(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute("SELECT id FROM job WHERE status = 'running' ORDER BY id").fetchall()
    return [int(r["id"]) for r in rows]


def fail_stale_job(conn: sqlite3.Connection, job_id: int) -> bool:
    """Close a job left 'running' by a process that is gone; False when it had ended anyway."""
    with transaction(conn):
        done = conn.execute(
            "UPDATE job SET status = 'failed', message = 'interrupted', outcome = 'interrupted', "
            "outcome_data = '{}', finished_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') "
            "WHERE id = ? AND status = 'running'",
            (job_id,),
        )
        closed = done.rowcount > 0
        if closed:
            row = conn.execute(
                "SELECT progress, message FROM job WHERE id = ?", (job_id,)
            ).fetchone()
            if row is not None:
                _append_job_log(conn, job_id, float(row["progress"]), str(row["message"]))
    return closed


# Another window's ask to stop a job; the process that runs the job reads it.
STOP_EVENT = "job.stop"


def request_stop(conn: sqlite3.Connection, job: JobRow) -> None:
    add_event(conn, kind=STOP_EVENT, volume_id=job.volume_id, payload={"job_id": job.id})


def stop_requested(conn: sqlite3.Connection, job_id: int, *, after_id: int) -> bool:
    events = events_after(conn, after_id=after_id, kind=STOP_EVENT)
    return any(e.payload.get("job_id") == job_id for e in events)


def create_batch_job(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None,
    provider: str,
    model: str,
    purpose: str,
    remote_id: str,
    request_count: int,
    status: str = "submitted",
) -> int:
    with transaction(conn):
        cur = conn.execute(
            "INSERT INTO batch_job "
            "(volume_id, provider, model, purpose, remote_id, status, request_count) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (volume_id, provider, model, purpose, remote_id, status, request_count),
        )
        return int(cur.lastrowid or 0)


def get_batch_job(conn: sqlite3.Connection, job_id: int) -> BatchJobRow:
    row = conn.execute("SELECT * FROM batch_job WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        raise NotFoundError(f"batch job {job_id}")
    return BatchJobRow(**dict(row))


def update_batch_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    status: str,
    completed_count: int | None = None,
    error: str | None = None,
) -> None:
    with transaction(conn):
        if completed_count is not None:
            changed = conn.execute(
                "UPDATE batch_job SET status = ?, completed_count = ?, error = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
                (status, completed_count, error, job_id),
            ).rowcount
        else:
            changed = conn.execute(
                "UPDATE batch_job SET status = ?, error = ?, "
                "updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now') WHERE id = ?",
                (status, error, job_id),
            ).rowcount
    if not changed:
        raise NotFoundError(f"batch job {job_id}")


def list_batch_jobs(
    conn: sqlite3.Connection, *, volume_id: int | None = None, status: str | None = None
) -> list[BatchJobRow]:
    clauses: list[str] = []
    params: list[object] = []
    if volume_id is not None:
        clauses.append("volume_id = ?")
        params.append(volume_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        f"SELECT * FROM batch_job {where} ORDER BY id DESC",
        params,
    ).fetchall()
    return [BatchJobRow(**dict(r)) for r in rows]
