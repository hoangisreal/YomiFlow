"""Which reasoning effort each step runs with (``[effort]``, ADR-0008)."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, get_args

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.engines.prescan.prompts import MAP_MAX_OUTPUT_REASONING
from yomiflow.engines.translate import dryrun
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.cli.app import settings_from
from yomiflow.interfaces.cli.parser import build_parser
from yomiflow.usecases import services
from yomiflow.usecases.config import (
    ConfigError,
    EffortStep,
    ModelChoice,
    Settings,
    StepEffort,
    effort_for,
    merge_app_settings,
    spare_effort,
)
from yomiflow.usecases.library.importing import import_epub

STEPS: tuple[EffortStep, ...] = get_args(EffortStep)


def test_without_levels_every_step_runs_as_it_did() -> None:
    settings = Settings(thinking="low")
    assert {s: effort_for(settings, s) for s in STEPS} == {
        "translate": "low",
        "prescan_map": "off",  # never followed [run] thinking
        "prescan_reduce": "off",
        "refine": "low",
        "review": "low",
        "fallback": "low",
    }
    assert spare_effort(settings, ModelChoice(provider="a", model="b")) == "low"


def test_a_step_uses_its_own_level_and_spares_follow_translating() -> None:
    effort = StepEffort(translate="medium", refine="off", spares={"a:b": "high"})
    settings = Settings(thinking="low", effort=effort)
    assert effort_for(settings, "refine") == "off"
    assert effort_for(settings, "review") == "low"
    assert effort_for(settings, "fallback") == "medium"
    assert spare_effort(settings, ModelChoice.parse("a:b")) == "high"
    assert spare_effort(settings, ModelChoice.parse("a:c")) == "medium"


def test_the_app_can_clear_a_level_of_the_config_file(tmp_path: Path) -> None:
    toml = {"effort": {"translate": "high", "review": "low"}}
    merged = merge_app_settings(toml, {"effort": {"translate": None}})
    assert Settings.from_config(merged).effort == StepEffort(review="low")
    cfg = tmp_path / "config.toml"
    cfg.write_text('[effort]\ntranslat = "low"\n')
    with pytest.raises(ConfigError):
        Settings.load(cfg)


def test_the_command_line_wins_except_for_reading_ahead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_text('[effort]\ntranslate = "low"\nreview = "low"\nprescan_map = "high"\n')
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(cfg))
    args = build_parser().parse_args(["--thinking", "medium", "list"])
    settings = settings_from(args)
    assert effort_for(settings, "translate") == effort_for(settings, "review") == "medium"
    assert effort_for(settings, "prescan_map") == "high"


def test_every_call_of_a_run_has_the_level_of_its_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    levels = StepEffort(
        translate="low",
        prescan_map="medium",
        prescan_reduce="high",
        refine="medium",
        review="high",
    )
    settings = Settings(data_dir=tmp_path / "data", effort=levels).all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [Chapter("c1.xhtml", "One", "<h1>One</h1><p>Rin waved.</p><p>“Hello,” Rin said.</p>")],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir)
    seen: dict[str, set[str]] = {}
    map_room: set[int | None] = set()
    real: Callable[..., LLMResult] = LLMRunner._attempts  # type: ignore[assignment]

    def spy(self: LLMRunner, request: LLMRequest, purpose: str, reserved: float) -> Any:
        seen.setdefault(purpose.split(".")[0] + "." + purpose.split(".")[1], set()).add(
            request.thinking
        )
        if purpose.startswith("prescan.map"):
            map_room.add(request.max_output_tokens)
        return real(self, request, purpose, reserved)

    monkeypatch.setattr(LLMRunner, "_attempts", spy)
    services.prescan(settings, vol)
    services.approve_bible(settings, vol)
    services.translate(settings, vol)
    services.refine(settings, vol, mode="session")
    services.refine(settings, vol, mode="editor")
    services.auto_review(settings, vol, run_editor=False)
    assert seen["prescan.cast"] == seen["prescan.map"] == {"medium"}
    assert map_room == {MAP_MAX_OUTPUT_REASONING}
    assert seen["prescan.reduce"] == {"high"}
    assert seen["translate.scene"] == {"low"}
    assert seen["translate.review"] == seen["translate.refine"] == {"medium"}
    assert seen["review.audit"] == {"high"}


def test_a_spare_model_thinks_at_its_own_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made: dict[str, object] = {}

    def make(choice: ModelChoice, *_a: Any, thinking: object = None, **_k: Any) -> LLMRunner:
        made[str(choice)] = thinking
        return LLMRunner(MockProvider(responder=dryrun.echo_reply))

    monkeypatch.setattr(services.translation, "make_runner", make)
    settings = Settings(
        data_dir=tmp_path,
        translate=ModelChoice.parse("deepseek:deepseek-flash"),
        translate_chain=(ModelChoice.parse("agy:a"), ModelChoice.parse("agy:b")),
        fallback=ModelChoice.parse("gemini:g"),
        review=ModelChoice.parse("agy:judge"),
        effort=StepEffort(
            translate="low", fallback="off", review="medium", spares={"agy:a": "high"}
        ),
    )
    settings.ensure_dirs()
    with open_db(settings.db_path):
        pass
    services.translator(settings, 1)
    assert made == {
        "deepseek:deepseek-flash": None,  # the engine's own level
        "agy:a": "high",
        "agy:b": "low",
        "gemini:g": "off",
        "agy:judge": "medium",
    }


def test_a_spare_made_the_translate_model_follows_the_translate_step() -> None:
    settings = Settings(
        translate=ModelChoice.parse("agy:a"),
        effort=StepEffort(translate="low", spares={"agy:a": "high"}),
    )
    assert spare_effort(settings, settings.translate) == "low"  # also what Compare runs it at


def test_scene_batches_leave_room_for_the_level_of_the_runner(tmp_path: Path) -> None:
    def groups(level: Thinking | None) -> int:
        runner = LLMRunner(MockProvider(responder=dryrun.echo_reply), thinking=level)
        eng = Translator(tmp_path / "x.db", runner=runner, model="m", thinking="off")
        lines = [
            cast(repo.SegmentRow, SimpleNamespace(source_text="word " * 400, ordinal=i))
            for i in range(20)
        ]
        return len(eng._batches(lines, []))

    assert groups("high") > groups(None)
