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


def test_replay_matches_full_request_and_consumes_each_answer_once(tmp_path: Path) -> None:
    from support.paths import load_script

    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.llm.types import LLMRequest, Message

    reference = load_script("bench/parity/reference.py")
    path = tmp_path / "private.jsonl"
    tape = reference.Tape(path, MockProvider(["first", "second", "retry"]))
    a = LLMRequest(model="m", messages=(Message(role="user", content="X"),))
    b = a.model_copy(update={"thinking": "low"})
    for request in (a, b, a):
        tape.complete(request)
    replay = reference.Tape(path)
    assert [replay.complete(r).text for r in (b, a, a)] == ["second", "first", "retry"]
    with pytest.raises(LookupError):
        replay.complete(a)
    with pytest.raises(FileExistsError):
        reference.Tape(path, MockProvider())


def test_nearest_rank_p95_and_even_median() -> None:
    from support.paths import load_script

    bench = load_script("bench/performance/measure.py")
    stats = bench.summary(list(range(20, 0, -1)))
    assert stats["p95"] == 19
    assert stats["median"] == 10.5


def test_benchmark_requires_isolation_before_any_run() -> None:
    from support.paths import load_script

    bench = load_script("bench/performance/measure.py")
    with pytest.raises(ValueError, match="data-dir"):
        bench.measure({"A": ["never-launched", "--data-dir", "{data}"], "B": ["missing"]}, 1)


def test_failed_freeze_can_retry_and_never_overwrites(tmp_path: Path) -> None:
    from support.paths import load_script

    from yomiflow.infra.store.db import connect

    reference = load_script("bench/parity/reference.py")
    connect(tmp_path / "yomiflow.db").close()
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="five consecutive"):
        reference.freeze(tmp_path, 1, out)
    assert not out.exists()
    out.mkdir()
    with pytest.raises(FileExistsError):
        reference.freeze(tmp_path, 1, out)
