"""bench/run_bench.py: each run is measured on the model it names."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings

pytestmark = pytest.mark.contract


def test_a_run_does_not_inherit_the_other_models_of_the_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location("run_bench", REPO_ROOT / "bench/run_bench.py")
    assert spec is not None and spec.loader is not None
    bench: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    monkeypatch.setattr(bench, "OUT", tmp_path)
    mine = Settings(translate_chain=(ModelChoice.parse("deepseek:deepseek-v4-pro"),))
    monkeypatch.setattr(bench.Settings, "load", classmethod(lambda _: mine))
    used: list[Settings] = []
    real = services.translator

    def translator(settings: Settings, volume_id: int) -> object:
        used.append(settings)
        return real(settings, volume_id)

    monkeypatch.setattr(bench.services, "translator", translator)
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>Rain fell.</p>")])

    result = bench.run_config(book, [1], None, ModelChoice.parse("echo:echo"))

    assert result["translated"] == result["segments"] > 0
    assert (used[0].translate_chain, used[0].fallback) == ((), None)
