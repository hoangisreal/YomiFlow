"""The log of model calls and what they cost."""

from __future__ import annotations

import sqlite3

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.repo.rows import (
    BadReplyRow,
    CallRow,
    CallTotals,
    CostSummary,
    JobRow,
    PurposeTotals,
    SpeedSample,
)

BAD_REPLIES_KEEP = 200  # newest kept per volume
BAD_REPLY_CHARS = 20_000


def model_speed(
    conn: sqlite3.Connection, *, provider: str, model: str, purpose: str, last: int
) -> SpeedSample:
    """Latency and output of a model's latest successful calls for one purpose."""
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(latency_ms), 0) AS latency_ms, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens FROM ("
        "SELECT latency_ms, output_tokens FROM llm_call WHERE provider = ? AND model = ? "
        "AND purpose = ? AND error IS NULL AND output_tokens > 0 AND latency_ms > 0 "
        "ORDER BY id DESC LIMIT ?)",
        (provider, model, purpose, last),
    ).fetchone()
    return SpeedSample(**dict(row))


def series_cost(conn: sqlite3.Connection, series_id: int) -> float:
    """Everything spent on a series, removed and replaced volumes included."""
    row = conn.execute(
        "SELECT COALESCE(SUM(c.cost_usd), 0) FROM llm_call c JOIN volume v ON v.id = c.volume_id "
        "WHERE v.series_id = ?",
        (series_id,),
    ).fetchone()
    return float(row[0])


def move_costs(conn: sqlite3.Connection, *, from_volume: int, to_volume: int) -> None:
    """Spent money follows the reimported volume, so its budget cap keeps counting."""
    conn.execute(
        "UPDATE llm_call SET volume_id = ?, chapter_id = NULL, scene_id = NULL "  # the old book's
        "WHERE volume_id = ?",
        (to_volume, from_volume),
    )


# ------------------------------------------------------------------ LLM usage / events
def record_llm_call(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None,
    purpose: str,
    provider: str,
    model: str,
    input_tokens: int = 0,
    output_tokens: int = 0,
    cache_hit_tokens: int = 0,
    cache_miss_tokens: int = 0,
    reasoning_tokens: int = 0,
    cost_usd: float = 0.0,
    latency_ms: int = 0,
    error: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    attempts: int = 1,
    chapter_id: int | None = None,
    scene_id: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO llm_call (volume_id, purpose, provider, model, input_tokens, output_tokens, "
        "cache_hit_tokens, cache_miss_tokens, reasoning_tokens, cost_usd, latency_ms, error, "
        "error_code, error_detail, attempts, chapter_id, scene_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            volume_id,
            purpose,
            provider,
            model,
            input_tokens,
            output_tokens,
            cache_hit_tokens,
            cache_miss_tokens,
            reasoning_tokens,
            cost_usd,
            latency_ms,
            error,
            error_code,
            error_detail,
            attempts,
            chapter_id,
            scene_id,
        ),
    )


def add_bad_reply(
    conn: sqlite3.Connection,
    *,
    volume_id: int | None,
    purpose: str,
    provider: str,
    model: str,
    problem: str,
    reply: str,
    chapter_id: int | None = None,
    scene_id: int | None = None,
) -> None:
    """Keep a reply the app could not use, dropping the volume's oldest beyond the limit."""
    with transaction(conn):
        conn.execute(
            "INSERT INTO bad_reply (volume_id, chapter_id, scene_id, purpose, provider, model, "
            "problem, reply) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                volume_id,
                chapter_id,
                scene_id,
                purpose,
                provider,
                model,
                problem,
                reply[:BAD_REPLY_CHARS],
            ),
        )
        conn.execute(
            "DELETE FROM bad_reply WHERE volume_id IS ? AND id <= ("
            "SELECT id FROM bad_reply WHERE volume_id IS ? ORDER BY id DESC LIMIT 1 OFFSET ?)",
            (volume_id, volume_id, BAD_REPLIES_KEEP),
        )


def list_bad_replies(
    conn: sqlite3.Connection, volume_id: int, *, limit: int = 50
) -> list[BadReplyRow]:
    """The newest replies of a volume the app could not use, newest first."""
    rows = conn.execute(
        "SELECT id, at, volume_id, chapter_id, scene_id, purpose, provider, model, problem, "
        "reply FROM bad_reply WHERE volume_id = ? ORDER BY id DESC LIMIT ?",
        (volume_id, limit),
    ).fetchall()
    return [BadReplyRow(**dict(r)) for r in rows]


def volume_cost(conn: sqlite3.Connection, volume_id: int | None = None) -> CostSummary:
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
        "COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens, "
        "COALESCE(SUM(cache_miss_tokens), 0) AS cache_miss_tokens, "
        "COALESCE(SUM(cost_usd), 0) AS cost_usd FROM llm_call "
        + ("" if volume_id is None else "WHERE volume_id = ?"),
        () if volume_id is None else (volume_id,),
    ).fetchone()
    return CostSummary(**dict(row))


_TOTALS = (
    "COUNT(*) AS calls, COALESCE(SUM(c.error IS NOT NULL), 0) AS failed, "
    "COALESCE(SUM(c.input_tokens), 0) AS input_tokens, "
    "COALESCE(SUM(c.cache_hit_tokens), 0) AS cache_hit_tokens, "
    "COALESCE(SUM(c.output_tokens), 0) AS output_tokens, "
    "COALESCE(SUM(c.reasoning_tokens), 0) AS reasoning_tokens, "
    "COALESCE(SUM(c.latency_ms), 0) AS latency_ms, COALESCE(SUM(c.cost_usd), 0) AS cost_usd "
)


def totals_by_purpose(conn: sqlite3.Connection, volume_id: int) -> list[PurposeTotals]:
    """What a volume used per call purpose (``prescan.map``, ``translate.scene``…)."""
    rows = conn.execute(
        f"SELECT c.purpose, {_TOTALS} FROM llm_call c WHERE c.volume_id = ? "
        "GROUP BY c.purpose ORDER BY c.purpose",
        (volume_id,),
    ).fetchall()
    return [PurposeTotals(**dict(r)) for r in rows]


def _calls_of(job: JobRow, *, whole_series: bool) -> tuple[str, tuple[object, ...]]:
    """WHERE of the calls made while a job ran on its volume, or on any volume of its series.

    A call has no job id: only one job works on a volume at a time, so its time tells."""
    volumes = (
        "c.volume_id IN (SELECT o.id FROM volume o JOIN volume v ON v.series_id = o.series_id "
        "WHERE v.id = ?)"
        if whole_series
        else "c.volume_id = ?"
    )
    return (
        f"WHERE {volumes} AND c.created_at >= ? AND (? IS NULL OR c.created_at <= ?) ",
        (job.volume_id, job.started_at, job.finished_at, job.finished_at),
    )


def calls_of_job(
    conn: sqlite3.Connection,
    job: JobRow,
    *,
    whole_series: bool = False,
    failed: bool = False,
    before_id: int | None = None,
    limit: int = 100,
) -> tuple[list[CallRow], bool]:
    """A job's newest calls first, and whether older ones exist. ``failed``: only those."""
    where, params = _calls_of(job, whole_series=whole_series)
    rows = conn.execute(
        "SELECT c.id, c.created_at, c.volume_id, h.ordinal AS chapter, c.purpose, c.provider, "
        "c.model, c.input_tokens, c.cache_hit_tokens, c.output_tokens, c.reasoning_tokens, "
        "c.cost_usd, c.latency_ms, c.attempts, c.error, c.error_code, c.error_detail "
        f"FROM llm_call c LEFT JOIN chapter h ON h.id = c.chapter_id {where}"
        "AND (? OR c.error IS NOT NULL) AND (? IS NULL OR c.id < ?) ORDER BY c.id DESC LIMIT ?",
        (*params, int(not failed), before_id, before_id, limit + 1),
    ).fetchall()
    return [CallRow(**dict(r)) for r in rows[:limit]], len(rows) > limit


def call_totals(conn: sqlite3.Connection, job: JobRow, *, whole_series: bool = False) -> CallTotals:
    where, params = _calls_of(job, whole_series=whole_series)
    row = conn.execute(f"SELECT {_TOTALS} FROM llm_call c {where}", params).fetchone()
    return CallTotals(**dict(row))
