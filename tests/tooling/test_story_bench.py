"""bench/story_bench.py: the stories it reads, the book it makes of them and what it counts."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from support.paths import REPO_ROOT

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases.config import Settings

pytestmark = pytest.mark.contract

STORIES = sorted((REPO_ROOT / "bench" / "stories").glob("*.txt"))
HEAD = '{"lang": "en", "title": "T", "characters": [], "edges": [], "glossary": []}\n'


def _load_module() -> Any:
    path = REPO_ROOT / "bench" / "story_bench.py"
    spec = importlib.util.spec_from_file_location("story_bench", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["story_bench"] = mod
    spec.loader.exec_module(mod)
    return mod


bench = _load_module()


@pytest.mark.parametrize("path", STORIES, ids=lambda p: p.stem)
def test_story_is_stored_line_by_line_with_the_errors_of_one_set(
    path: Path, tmp_path: Path
) -> None:
    story = bench.read_story(path)
    settings = Settings(data_dir=tmp_path).all_on("echo")

    volume_id = bench.import_translated(settings, story, 2)

    with open_db(settings.db_path) as conn:
        pairs = bench.segments_of(conn, volume_id, story)
        stored = repo.get_translations(conn, [seg.id for seg, _ in pairs])
        scenes = {seg.scene_id for seg, _ in pairs}
    assert len(scenes) == sum(len(ch.scenes) for ch in story.chapters)
    for seg, line in pairs:
        wrong = line.planted.get(2)
        assert stored[seg.id].text == (wrong.text if wrong else line.text)


def test_stories_hold_enough_errors_to_measure_a_review() -> None:
    lines = [line for path in STORIES for line in bench.read_story(path).lines()]
    for errors in (1, 2):
        planted = [line.planted[errors] for line in lines if errors in line.planted]
        assert sum(p.major for p in planted) >= 60
        assert len(lines) - len(planted) >= 150


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        ("# A | B\nS: One.\nS: Two.\n", "story.txt:4"),
        ("# A | B\nS: One.\n", "no translation"),
        ("# A | B\nS: One.\nV: Một.\n!1M meaning: Một.\n", "not wrong at all"),
        ("# A | B\nS: One.\nV: Một.\n!3M meaning: Hai.\n", "cannot read"),
    ],
)
def test_a_malformed_story_names_its_line(tmp_path: Path, body: str, problem: str) -> None:
    path = tmp_path / "story.txt"
    path.write_text(HEAD + body, encoding="utf-8")
    with pytest.raises(ValueError, match=problem):
        bench.read_story(path)


def test_config_reads_the_level_from_the_spec_or_the_agent_model_name() -> None:
    assert bench.Config.parse("deepseek:deepseek-flash@medium").effort == "medium"
    assert bench.Config.parse("agy:gemini-helium-high").effort == "high"
    assert bench.Config.parse("agy:gemini-helium-high").choice.model == "gemini-helium-high"
    assert bench.Config.parse("deepseek:deepseek-flash").effort == "off"


def test_paid_models_need_yes(capsys: pytest.CaptureFixture[str]) -> None:
    assert bench.main(["tokens", "--config", "deepseek:deepseek-flash"]) == 2
    assert "--yes" in capsys.readouterr().out


def test_tokens_runs_every_step_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(bench, "OUT", tmp_path)
    monkeypatch.setattr(bench.Settings, "load", classmethod(lambda _: Settings()))

    assert bench.main(["tokens", "--config", "echo:echo", "--story", "night-library"]) == 0

    table = capsys.readouterr().out
    for step in ("prescan.map", "translate.scene", "translate.review", "review.audit"):
        assert f"`{step}`" in table
    assert (tmp_path / "tokens.md").is_file()


def test_review_reads_a_story_clean_and_with_each_error_set_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(bench, "OUT", tmp_path)
    monkeypatch.setattr(bench.Settings, "load", classmethod(lambda _: Settings()))

    assert bench.main(["review", "--config", "echo:echo", "--story", "night-library"]) == 0

    lines = list(bench.read_story(REPO_ROOT / "bench" / "stories" / "night-library.txt").lines())
    planted = [line.planted[n] for line in lines for n in (1, 2) if n in line.planted]
    # The offline model reads nothing, so every planted error counts as missed.
    assert f"| 0/{sum(p.major for p in planted)} (0%) |" in capsys.readouterr().out
    assert (tmp_path / "review.md").is_file()


def test_table_gives_reasoning_per_token_of_answer() -> None:
    step = bench.StepTokens(calls=1, output_tokens=150, reasoning_tokens=50, seconds=2)
    assert "| 0.50 | 2 |" in bench.tokens_table({"m": {"translate.scene": step}})


def test_judge_counts_lines_found_missed_and_wrongly_reported(tmp_path: Path) -> None:
    story = bench.read_story(STORIES[0])
    settings = Settings(data_dir=tmp_path).all_on("echo")
    volume_id = bench.import_translated(settings, story, 1)
    with open_db(settings.db_path) as conn:
        pairs = bench.segments_of(conn, volume_id, story)
    wrong = [seg for seg, line in pairs if 1 in line.planted and line.planted[1].major]
    clean = next(seg for seg, line in pairs if 1 not in line.planted)

    def said(segment_id: int) -> object:
        return bench.ReadFinding(
            segment_id=segment_id,
            chapter_id=1,
            chapter=1,
            ordinal=1,
            kind="meaning",
            severity="major",
            quote="x",
        )

    found = bench.judge(pairs, [said(wrong[0].id), said(wrong[0].id), said(clean.id)], 1)

    assert (found.major_found, found.major) == (1, len(wrong))
    assert (found.false_alarms, found.false_majors) == (1, 1)
    assert sum(n.startswith("MISSED major") for n in found.notes) == len(wrong) - 1
