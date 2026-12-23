"""The log of model calls and what they cost."""

from __future__ import annotations

import sqlite3

from yomiflow.infra.store.repo.rows import CallGroup, CallRow, CostSummary, SpeedSample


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
    conn.execute("UPDATE llm_call SET volume_id = ? WHERE volume_id = ?", (to_volume, from_volume))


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
) -> None:
    conn.execute(
        "INSERT INTO llm_call (volume_id, purpose, provider, model, input_tokens, output_tokens, "
        "cache_hit_tokens, cache_miss_tokens, reasoning_tokens, cost_usd, latency_ms, error) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
        ),
    )


def call_groups(conn: sqlite3.Connection, volume_id: int) -> list[CallGroup]:
    """LLM calls of a volume grouped by purpose and model, costliest first."""
    rows = conn.execute(
        "SELECT purpose, model, COUNT(*) AS calls, SUM(input_tokens) AS input_tokens, "
        "SUM(output_tokens) AS output_tokens, SUM(cost_usd) AS cost_usd, "
        "SUM(error IS NOT NULL) AS errors FROM llm_call WHERE volume_id = ? "
        "GROUP BY purpose, model ORDER BY cost_usd DESC, purpose",
        (volume_id,),
    ).fetchall()
    return [CallGroup(**dict(r)) for r in rows]


def failed_calls(conn: sqlite3.Connection, volume_id: int, limit: int = 50) -> list[CallRow]:
    rows = conn.execute(
        "SELECT id, created_at, purpose, model, cost_usd, latency_ms, error FROM llm_call "
        "WHERE volume_id = ? AND error IS NOT NULL ORDER BY id DESC LIMIT ?",
        (volume_id, limit),
    ).fetchall()
    return [CallRow(**dict(r)) for r in rows]


def volume_cost(conn: sqlite3.Connection, volume_id: int | None = None) -> CostSummary:
    row = conn.execute(
        "SELECT COUNT(*) AS calls, COALESCE(SUM(input_tokens), 0) AS input_tokens, "
        "COALESCE(SUM(output_tokens), 0) AS output_tokens, "
        "COALESCE(SUM(cache_hit_tokens), 0) AS cache_hit_tokens, "
        "COALESCE(SUM(cache_miss_tokens), 0) AS cache_miss_tokens, "
        "COALESCE(SUM(cost_usd), 0) AS cost_usd FROM llm_call "
        "WHERE ? IS NULL OR volume_id = ?",
        (volume_id, volume_id),
    ).fetchone()
    return CostSummary(**dict(row))


def cost_by_purpose(conn: sqlite3.Connection, volume_id: int) -> dict[str, float]:
    """USD spent on a volume per call purpose (``prescan.map``, ``translate.scene``…)."""
    rows = conn.execute(
        "SELECT purpose, COALESCE(SUM(cost_usd), 0) FROM llm_call WHERE volume_id = ? "
        "GROUP BY purpose ORDER BY purpose",
        (volume_id,),
    ).fetchall()
    return {str(r[0]): float(r[1]) for r in rows}
