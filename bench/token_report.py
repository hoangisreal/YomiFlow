"""Numeric token & cost breakdown from ``llm_call`` (never reads book text).

Usage:
    uv run python bench/token_report.py --db data/yomiflow.db
    uv run python bench/token_report.py --db data/yomiflow.db --volume-id 1 --json
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Row:
    purpose: str
    model: str
    calls: int
    input_tokens: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    output_tokens: int
    reasoning_tokens: int
    cost_usd: float
    hit_pct: float
    share_pct: float


def load_report(db_path: Path, *, volume_id: int | None = None) -> list[Row]:
    """Query aggregate token and cost stats from ``llm_call`` only."""
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        if volume_id is not None:
            raw = conn.execute(
                "SELECT purpose, model, COUNT(*), "
                "COALESCE(SUM(input_tokens), 0), COALESCE(SUM(cache_hit_tokens), 0), "
                "COALESCE(SUM(cache_miss_tokens), 0), COALESCE(SUM(output_tokens), 0), "
                "COALESCE(SUM(reasoning_tokens), 0), COALESCE(SUM(cost_usd), 0.0) "
                "FROM llm_call WHERE volume_id = ? "
                "GROUP BY purpose, model ORDER BY SUM(cost_usd) DESC, purpose, model",
                (volume_id,),
            ).fetchall()
        else:
            raw = conn.execute(
                "SELECT purpose, model, COUNT(*), "
                "COALESCE(SUM(input_tokens), 0), COALESCE(SUM(cache_hit_tokens), 0), "
                "COALESCE(SUM(cache_miss_tokens), 0), COALESCE(SUM(output_tokens), 0), "
                "COALESCE(SUM(reasoning_tokens), 0), COALESCE(SUM(cost_usd), 0.0) "
                "FROM llm_call "
                "GROUP BY purpose, model ORDER BY SUM(cost_usd) DESC, purpose, model",
            ).fetchall()
    finally:
        conn.close()

    total_usd = sum(float(r[8]) for r in raw)
    rows: list[Row] = []
    for purpose, model, calls, inp, hit, miss, out, reasoning, usd in raw:
        inp_i = int(inp)
        hit_i = int(hit)
        usd_f = float(usd)
        hit_pct = round(100.0 * hit_i / inp_i, 1) if inp_i > 0 else 0.0
        share_pct = round(100.0 * usd_f / total_usd, 1) if total_usd > 0 else 0.0
        rows.append(
            Row(
                purpose=str(purpose),
                model=str(model),
                calls=int(calls),
                input_tokens=inp_i,
                cache_hit_tokens=hit_i,
                cache_miss_tokens=int(miss),
                output_tokens=int(out),
                reasoning_tokens=int(reasoning),
                cost_usd=round(usd_f, 6),
                hit_pct=hit_pct,
                share_pct=share_pct,
            )
        )
    return rows


def format_markdown(rows: list[Row]) -> str:
    header = (
        "| Purpose | Model | Calls | Input | Hit | Miss | Hit% | Output | USD | Share% |\n"
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|"
    )
    lines = [header]
    for r in rows:
        lines.append(
            f"| `{r.purpose}` | `{r.model}` | {r.calls} | {r.input_tokens:,} | "
            f"{r.cache_hit_tokens:,} | {r.cache_miss_tokens:,} | {r.hit_pct:.1f}% | "
            f"{r.output_tokens:,} | ${r.cost_usd:.4f} | {r.share_pct:.1f}% |"
        )
    if rows:
        calls = sum(r.calls for r in rows)
        inp = sum(r.input_tokens for r in rows)
        hit = sum(r.cache_hit_tokens for r in rows)
        miss = sum(r.cache_miss_tokens for r in rows)
        out = sum(r.output_tokens for r in rows)
        total_usd = sum(r.cost_usd for r in rows)
        hit_pct = (100.0 * hit / inp) if inp > 0 else 0.0
        total_share = "100.0%" if total_usd > 0 else "0.0%"
        lines.append(
            f"| **Total** | | **{calls}** | **{inp:,}** | **{hit:,}** | **{miss:,}** | "
            f"**{hit_pct:.1f}%** | **{out:,}** | **${total_usd:.4f}** | **{total_share}** |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("data/yomiflow.db"))
    parser.add_argument("--volume-id", type=int, default=None)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        print(f"DB not found: {args.db}", file=sys.stderr)
        return 2
    rows = load_report(args.db, volume_id=args.volume_id)
    if args.as_json:
        print(json.dumps([asdict(r) for r in rows], indent=2))
    else:
        print(format_markdown(rows), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
