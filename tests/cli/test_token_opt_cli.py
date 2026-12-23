"""CLI flag wiring tests for token optimization flags (prescan, translate, fix-pronouns, refine)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from yomiflow.content.bible.model import Bible
from yomiflow.engines.translate.engine import RunStats
from yomiflow.interfaces import cli
from yomiflow.usecases import services


def test_cli_wires_token_optimization_flags(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    data = ["--data-dir", str(tmp_path / "d"), "--dry-run"]

    def fake_prescan(settings: Any, vid: int, **kw: Any) -> Bible:
        seen["prescan"] = (vid, kw.get("compact_reduce"))
        return Bible(series="S")

    def fake_translate(settings: Any, vid: int, **kw: Any) -> RunStats:
        seen["translate"] = (vid, settings.dynamic_bible, settings.compact_tags)
        return RunStats()

    def fake_fix(settings: Any, vid: int, **kw: Any) -> RunStats:
        seen["fix"] = (vid, kw.get("standalone"))
        return RunStats()

    def fake_refine(settings: Any, vid: int, **kw: Any) -> RunStats:
        seen["refine"] = (vid, kw.get("policy"))
        return RunStats()

    monkeypatch.setattr(services, "prescan", fake_prescan)
    monkeypatch.setattr(services, "prescan_map_failures", lambda *_a, **_k: [])
    monkeypatch.setattr(services, "translate", fake_translate)
    monkeypatch.setattr(services, "fix_pronouns", fake_fix)
    monkeypatch.setattr(services, "refine", fake_refine)
    monkeypatch.setattr(cli.translation, "_chapter_ids", lambda *_a, **_k: None)
    monkeypatch.setattr(cli.review, "_chapter_ids", lambda *_a, **_k: None)

    assert cli.main([*data, "prescan", "1", "--compact-reduce"]) == 0
    assert seen["prescan"] == (1, True)

    assert cli.main([*data, "translate", "1", "--dynamic-bible", "--compact-tags"]) == 0
    assert seen["translate"] == (1, True, True)

    assert cli.main([*data, "fix-pronouns", "1", "--standalone"]) == 0
    assert seen["fix"] == (1, True)

    assert cli.main([*data, "refine", "1", "--policy", "flagged"]) == 0
    assert seen["refine"] == (1, "flagged")
