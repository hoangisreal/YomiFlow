"""Fixing pronouns and retranslating a scene as a use case: engine, then QA on the same lines."""

from __future__ import annotations

from pathlib import Path

import pytest
from support.pipeline import flagged_volume, make_runner
from support.yf_helpers import translator_responder

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services import translation


def _use(monkeypatch: pytest.MonkeyPatch, mock: MockProvider) -> None:
    def runner(*_args: object, **_kw: object) -> LLMRunner:
        return make_runner(mock)

    monkeypatch.setattr(translation, "make_runner", runner)


def _library(tmp_path: Path) -> tuple[Settings, int, repo.SegmentRow]:
    """A translated volume whose QA inbox holds Rin's forbidden pronoun."""
    _db, conn, vol, rin, _notes = flagged_volume(tmp_path / "made")
    settings = Settings(data_dir=tmp_path / "data", fallback=None)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("VACUUM INTO ?", (str(settings.db_path),))
    conn.close()
    with open_db(settings.db_path) as own:
        run_qa(own, vol)
    return settings, vol, rin


def _pronoun_warnings(settings: Settings, vol: int) -> list[int | None]:
    with open_db(settings.db_path) as conn:
        issues = repo.list_qa_issues(conn, volume_id=vol)
        return [i.segment_id for i in issues if i.code == "pronoun"]


def _text(settings: Settings, segment_id: int) -> str:
    with open_db(settings.db_path) as conn:
        return repo.get_translations(conn, [segment_id])[segment_id].text


@pytest.mark.parametrize("standalone", [False, True])
def test_fixing_pronouns_rewrites_the_line_and_clears_its_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, standalone: bool
) -> None:
    settings, vol, rin = _library(tmp_path)
    assert _pronoun_warnings(settings, vol) == [rin.id]
    good = "“Chào,” Rin nói. “Cậu ngủ ngon không?”"
    mock = MockProvider(responder=lambda _r: f"[{rin.ordinal}] {good}")
    _use(monkeypatch, mock)
    stats = services.fix_pronouns(settings, vol, standalone=standalone)
    assert stats.segments_written == 1 and len(mock.calls) == 1
    assert _text(settings, rin.id) == good
    assert _pronoun_warnings(settings, vol) == []
    # Nothing is left to fix: a second run asks no model.
    assert services.fix_pronouns(settings, vol, standalone=standalone) == RunStats()
    assert len(mock.calls) == 1


def test_a_fix_that_keeps_the_wrong_pronoun_keeps_the_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, rin = _library(tmp_path)
    still_wrong = "“Chào,” Rin nói. “Mày ngủ có ngon không?”"
    _use(monkeypatch, MockProvider(responder=lambda _r: f"[{rin.ordinal}] {still_wrong}"))
    services.fix_pronouns(settings, vol)
    assert _pronoun_warnings(settings, vol) == [rin.id]


def test_retranslating_a_scene_replaces_machine_lines_only_and_reruns_qa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, rin = _library(tmp_path)
    with open_db(settings.db_path) as conn:
        other = next(s for s in repo.list_segments(conn, scene_id=rin.scene_id) if s.id != rin.id)
        repo.set_human_translation(conn, segment_id=other.id, text="Bản sửa tay.")
    mock = MockProvider(responder=translator_responder)
    _use(monkeypatch, mock)
    stats = services.retranslate_scene(settings, rin.scene_id)
    assert mock.calls and stats.segments_written >= 1
    assert _text(settings, rin.id).startswith("VI·")
    assert _text(settings, other.id) == "Bản sửa tay."
    assert _pronoun_warnings(settings, vol) == []
