"""Combined editing (ADR-0006): the translate model proofreads everything, then the review model
edits only the scenes that still have a finding."""

from pathlib import Path
from typing import Any

import pytest
from support.pipeline import flagged_volume

from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort

OWN = "mock-model"
EDITOR = "editor-model"
FIXED = "“Chào,” Rin nói. “Cậu ngủ ngon không?”"


class _Desk:
    """A translated volume of five scenes, one with a wrong pronoun; who was asked what."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        _db, made, self.vol, self.rin, self.notes = flagged_volume(tmp_path)
        self.settings = Settings(data_dir=tmp_path / "d", refine_mode="both").all_on("echo", OWN)
        self.settings.review = ModelChoice(provider="echo", model=EDITOR)
        self.settings.ensure_dirs()
        self.conn = connect(self.settings.db_path)
        made.commit()
        made.backup(self.conn)
        self._translate_the_rest()
        services.qa(self.settings, self.vol)
        self.asked: list[tuple[str, str]] = []
        self.budgets: list[Budget] = []
        self.replies = {OWN: "OK", EDITOR: f"[{self.rin.ordinal}] {FIXED} {self.notes}"}

        def answer(request: LLMRequest) -> str:
            self.asked.append((request.model, request.messages[-1].content))
            return self.replies[request.model]

        monkeypatch.setattr(
            services.runners, "make_provider", lambda *_a, **_k: MockProvider(responder=answer)
        )
        real = services.runners.volume_budget

        def budget(*args: Any, **kw: Any) -> Budget:
            self.budgets.append(real(*args, **kw))
            return self.budgets[-1]

        monkeypatch.setattr("yomiflow.usecases.services.review.volume_budget", budget)

    def _translate_the_rest(self) -> None:
        """The fixture echoes the English, which is a finding in every scene."""
        vietnamese = {
            "The morning": "Buổi sáng ở thị trấn nhỏ thật yên tĩnh.",
            "“Not at all": "“Không hề,” Tomo đáp.",
            "The guild": "Sảnh hội thơm mùi bánh mì.",
            "<t1>I should": "<t1>Lẽ ra mình không nên đến đây,</t1> Tomo nghĩ.",
            "Night fell": "Đêm buông xuống dòng sông.",
            "“We leave": "“Bình minh chúng ta lên đường,” Rin nói.",
            "<t1>Nested": "<t1>Chữ <t2>đứng</t2> lồng nhau.</t1>",
        }
        for seg in repo.list_segments(self.conn, volume_id=self.vol):
            for start, text in vietnamese.items():
                if seg.source_text.startswith(start):
                    repo.write_machine_translation(
                        self.conn,
                        segment_id=seg.id,
                        text=text,
                        origin="llm",
                        model="m",
                        cache_key=None,
                    )
        self.conn.commit()

    def text(self) -> str:
        return repo.get_translations(self.conn, [self.rin.id])[self.rin.id].text

    def edit(self) -> list[str]:
        """The models asked, in order."""
        self.asked.clear()
        self.progress: list[float] = []
        self.stats = services.refine(
            self.settings, self.vol, progress=lambda frac, _msg: self.progress.append(frac)
        )
        return [model for model, _ in self.asked]


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    return _Desk(tmp_path, monkeypatch)


def test_the_review_model_gets_only_the_scenes_with_a_finding(desk: _Desk) -> None:
    asked = desk.edit()
    assert asked.count(OWN) == 5 and asked[5:] == [EDITOR]
    assert "Mày ngủ ngon" in desk.asked[-1][1]
    assert desk.text() == FIXED
    assert desk.stats.edits_accepted == 1 and desk.stats.scenes == 6
    assert len(desk.budgets) == 1  # both passes count against the one cap
    assert desk.progress == sorted(desk.progress) and desk.progress[-1] == 1.0


def test_a_second_run_asks_nobody_though_the_review_model_changed_a_scene(desk: _Desk) -> None:
    desk.edit()
    assert desk.edit() == []
    # A scene translated again goes through both once more; the others stay as they are.
    repo.write_machine_translation(
        desk.conn,
        segment_id=desk.rin.id,
        text="“Chào,” Rin nói. “Mày ngủ có ngon không?”",
        origin="llm",
        model="m",
        cache_key=None,
        notes=desk.notes,
    )
    desk.conn.commit()
    services.qa(desk.settings, desk.vol)
    assert desk.edit() == [OWN, EDITOR]


def test_what_the_translate_model_could_not_fix_goes_to_the_review_model(desk: _Desk) -> None:
    desk.replies[OWN] = f"[{desk.rin.ordinal}] {FIXED} {desk.notes}"
    assert EDITOR not in desk.edit()  # it fixed the only finding itself

    other = next(
        s
        for s in repo.list_segments(desk.conn, volume_id=desk.vol)
        if s.scene_id != desk.rin.scene_id
    )
    desk.replies[OWN] = f"? [{other.ordinal}] not sure who is meant"
    desk.replies[EDITOR] = "OK"
    desk.asked.clear()
    services.refine(desk.settings, desk.vol, force=True)
    assert [m for m, _ in desk.asked].count(EDITOR) == 1
    assert "not sure who is meant" in desk.asked[-1][1]


def test_a_hand_edited_line_stays_as_it_is(desk: _Desk) -> None:
    mine = "“Chào,” Rin nói. “Mày ngủ ngon chứ?”"
    services.edit_segment(desk.settings, desk.rin.id, mine)
    desk.edit()
    assert desk.text() == mine


def test_the_plan_prices_both_passes(desk: _Desk) -> None:
    settings = Settings(data_dir=desk.settings.data_dir).all_on("deepseek", "deepseek-flash")
    settings.review = ModelChoice.parse("deepseek:deepseek-v4-pro")

    def plan(mode: str, level: str = "off") -> planning.PipelinePlan:
        update = {"refine_mode": mode, "effort": StepEffort.model_validate({"refine": level})}
        return planning.plan(settings.model_copy(update=update), desk.vol)

    session, editor, both = (plan(m).step_usd["refine"] for m in ("session", "editor", "both"))
    assert session and editor and both
    assert both == pytest.approx(session + editor * planning.FINDINGS_SHARE)
    thinking = plan("both", "high")
    assert thinking.reasoning and (thinking.step_usd["refine"] or 0) > both
    assert thinking.low_minutes > plan("both").low_minutes
    assert plan("both").stage_models["refine"] == (
        "deepseek:deepseek-flash + deepseek:deepseek-v4-pro"
    )
    unpriced = settings.model_copy(update={"review": ModelChoice.parse("openrouter:x/y")})
    settings = unpriced
    assert plan("both").step_usd["refine"] is None and plan("both").unpriced == ["openrouter:x/y"]
