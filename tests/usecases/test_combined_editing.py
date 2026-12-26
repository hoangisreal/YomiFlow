"""Combined editing (ADR-0006): the translate model proofreads everything, then the review model
edits only the scenes that still have a finding."""

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.pipeline import flagged_volume

from yomiflow.engines.translate import refine
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import ProviderError, RefusalError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.cli import spending
from yomiflow.interfaces.web.jobs.kinds import start_checked
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.services.review import SESSION_SHARE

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

        self.fails: Callable[[str, str], bool] = lambda _model, _asked: False

        def answer(request: LLMRequest) -> str:
            asked = (request.model, request.messages[-1].content)
            self.asked.append(asked)
            if self.fails(*asked):
                raise RefusalError("no")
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


def test_a_scene_the_first_pass_failed_on_is_proofread_in_the_next_run(desk: _Desk) -> None:
    desk.settings.concurrency = 1  # so that the first request is about the scene with the finding
    desk.fails = lambda _model, _asked: len(desk.asked) == 1
    desk.edit()
    assert "Mày ngủ ngon" in desk.asked[0][1]
    assert desk.text() == FIXED  # the editor saw the scene all the same
    assert desk.edit() == [OWN]


def test_a_second_pass_stopped_inside_a_scene_does_not_undo_the_first(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One line per request, as in a very long scene; the request after the edit fails.
    monkeypatch.setattr(refine, "estimate_source_tokens", lambda *_a: 6_000)
    desk.fails = lambda model, _asked: model == EDITOR and desk.text() == FIXED
    desk.edit()
    assert desk.text() == FIXED and "Mày ngủ ngon" not in desk.asked[-1][1]  # the one that failed
    desk.fails = lambda _model, _asked: False
    assert desk.edit() == []  # neither pass has anything left to do


def test_a_stop_between_the_passes_goes_on_with_the_second(desk: _Desk) -> None:
    stop = threading.Event()

    def progress(frac: float, _msg: str) -> None:
        if frac >= SESSION_SHARE:
            stop.set()

    with pytest.raises(Cancelled):
        services.refine(desk.settings, desk.vol, progress=progress, cancel=stop)
    assert {model for model, _ in desk.asked} == {OWN}
    assert desk.edit() == [EDITOR] and desk.text() == FIXED


def test_an_earlier_pass_of_the_review_model_does_not_hide_a_finding(desk: _Desk) -> None:
    fixed, desk.replies[EDITOR] = desk.replies[EDITOR], "OK"
    services.refine(desk.settings, desk.vol, mode="editor")
    desk.replies[EDITOR] = fixed
    assert desk.edit()[-1] == EDITOR and desk.text() == FIXED


def test_a_review_model_that_cannot_run_is_refused_before_the_first_pass(desk: _Desk) -> None:
    desk.settings.review = ModelChoice(provider="echo", model="x:free")
    with pytest.raises(ProviderError, match="free"):
        desk.edit()
    assert desk.asked == []


def test_a_finding_on_a_hand_edited_line_sends_nothing(desk: _Desk) -> None:
    services.edit_segment(desk.settings, desk.rin.id, f"{FIXED} {desk.notes}")
    services.qa(desk.settings, desk.vol)
    found = repo.list_qa_issues(desk.conn, volume_id=desk.vol)
    assert desk.rin.id in {i.segment_id for i in found}
    assert EDITOR not in desk.edit()


def test_a_scene_written_by_hand_is_not_proofread(desk: _Desk) -> None:
    for seg in repo.list_segments(desk.conn, scene_id=desk.rin.scene_id):
        repo.set_human_translation(desk.conn, segment_id=seg.id, text=f"Dòng {seg.ordinal}.")
    desk.conn.commit()
    asked = desk.edit()
    assert asked.count(OWN) == 4  # of five scenes: there was no line it could have changed
    assert desk.progress[-1] == 1.0


def test_every_gate_knows_that_both_models_are_paid(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(data_dir=desk.settings.data_dir, refine_mode="both").all_on("echo")
    settings.review = ModelChoice.parse("deepseek:deepseek-v4-pro")
    assert spending._spends(settings, "refine", "both")
    assert not spending._spends(settings, "refine", "session")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for kind in ("refine", "pipeline"):
        with pytest.raises(services.ModelNotReadyError):
            start_checked(JobManager(settings.db_path), settings, desk.vol, kind)
