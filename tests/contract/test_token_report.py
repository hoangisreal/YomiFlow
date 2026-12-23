"""Tests for bench/token_report.py numeric llm_call aggregation."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest
from support.paths import REPO_ROOT

from yomiflow.infra.store.db import open_db

pytestmark = pytest.mark.contract


def _load_module() -> object:
    path = REPO_ROOT / "bench" / "token_report.py"
    spec = importlib.util.spec_from_file_location("token_report", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["token_report"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_token_report_aggregates_numeric_llm_calls(tmp_path: Path) -> None:
    db_path = tmp_path / "yomiflow.db"
    with open_db(db_path) as conn:
        conn.execute(
            "INSERT INTO llm_call "
            "(volume_id, purpose, provider, model, input_tokens, cache_hit_tokens, "
            "cache_miss_tokens, output_tokens, cost_usd) "
            "VALUES "
            "(NULL, 'translate.scene', 'deepseek', 'deepseek-flash', 1000, 800, 200, 300, 0.04)"
        )
        conn.execute(
            "INSERT INTO llm_call "
            "(volume_id, purpose, provider, model, input_tokens, cache_hit_tokens, "
            "cache_miss_tokens, output_tokens, cost_usd) "
            "VALUES (NULL, 'prescan.map', 'deepseek', 'deepseek-flash', 500, 100, 400, 100, 0.01)"
        )
    assert isinstance(db_path, Path)
    mod = _load_module()
    rows = mod.load_report(db_path)  # type: ignore[attr-defined]
    assert len(rows) == 2
    assert rows[0].purpose == "translate.scene"
    assert rows[0].hit_pct == 80.0
    assert rows[0].share_pct == 80.0
    md = mod.format_markdown(rows)  # type: ignore[attr-defined]
    assert "translate.scene" in md
    assert "**Total**" in md
    assert "$0.0500" in md
    # Ensure read-only handle still works cleanly when DB is missing.
    assert mod.main(["--db", str(tmp_path / "missing.db")]) == 2  # type: ignore[attr-defined]
    assert sqlite3.sqlite_version
