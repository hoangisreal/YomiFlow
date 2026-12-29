"""A run that was stopped in its AI review goes on where it was: nothing is paid for twice
(ADR-0023, ADR-0025)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import shutil
import threading
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Character, Edge
from yomiflow.infra.llm.errors import RefusalError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import pipeline, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

CHAPTERS = 2
FINE, FIXED, REDONE, LEFT, RUDE = range(5)  # what becomes of a chapter's lines, in order
SOURCE = [
    "The rain fell on street {0} all night long.",
    "The lamp went out in room {0} after that.",
    "Nobody spoke for a while in house {0}.",
    "The old clock of tower {0} had stopped.",
    "“You should go home now,” Rin said to Tomo in {0}.",
]
SCORES = {"terminology_score": 90, "consistency_score": 90, "style_score": 90}


class Killed(BaseException):
    """The program was gone while a call was out."""


class Desk:
    """An automatic run over a small book. Of each chapter's lines the review fixes one, a second
    translation another, and one keeps its finding, as does one with a wrong pronoun."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **options: Any) -> None:
        self.tmp_path = tmp_path
        self.calls: list[tuple[str, str]] = []
        self.on_call: Callable[[int], None] = lambda _nth: None
        self.lock = threading.Lock()
        monkeypatch.setattr(
            services.runners,
            "make_provider",
            lambda *_a, **_k: MockProvider(responder=self.answer),
        )
        self.base = Settings(data_dir=tmp_path / "base", concurrency=1, **options)
        self.base = self.base.all_on("deepseek", "deepseek-flash").model_copy(update=options)
        self.base.ensure_dirs()
        chapters = [
            Chapter(f"c{n}.xhtml", f"Part {n}", "".join(f"<p>{s.format(n)}</p>" for s in SOURCE))
            for n in range(1, CHAPTERS + 1)
        ]
        epub = build_epub(tmp_path / "src.epub", chapters)
        with open_db(self.base.db_path) as conn:
            self.vol = import_epub(conn, epub, books_dir=self.base.books_dir, series="S")
        services.prescan(self.base, self.vol)
        with open_db(self.base.db_path) as conn, transaction(conn):
            series = repo.get_volume(conn, self.vol).series_id
            bible = load_bible(conn, series)
            bible.characters = [
                Character(id="rin", code="Rn", name="Rin", gender="female"),
                Character(id="tomo", code="Tm", name="Tomo", gender="male"),
            ]
            bible.edges = [
                Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")
            ]
            save_bible(conn, series, bible)
        services.translate(self.base, self.vol)
        services.approve_bible(self.base, self.vol)

    def answer(self, request: LLMRequest) -> str:
        system, asked = request.messages[0].content, request.messages[-1].content
        first = asked.splitlines()[0]
        kind = next(
            (
                kind
                for kind, there in {
                    "resolve": "CẦN XỬ LÝ" in asked,
                    "audit": "terminology_score" in system,
                    "read": "người soát bản dịch" in system,
                    "consistency": "tổng biên tập rà soát" in system,
                    "redo": asked.startswith("Dịch lại"),
                    "pronoun": asked.startswith("Sửa xưng hô"),
                    "refine": asked.startswith("Soát lại cảnh") or "TASK: refine" in system,
                    "translate": "TASK: translate" in system,
                }.items()
                if there
            ),
            "prescan",
        )
        with self.lock:
            self.calls.append((kind, asked))
            nth = len(self.calls)
        self.on_call(nth)
        if kind == "resolve":
            lines = [int(n) for n in re.findall(r"CẦN XỬ LÝ #(\d+)", asked)]
            return json.dumps({"decisions": [self._decide(n) for n in lines]})
        if kind in ("translate", "pronoun", "redo"):
            lines = [int(n) for n in re.findall(r"\[(\d+)\]", first)]
            return "\n".join(self._line(n, again=kind == "redo") for n in lines)
        return {
            "audit": json.dumps(SCORES),
            "read": '{"errors": []}',
            "consistency": '{"findings": []}',
            "refine": "OK",
        }.get(kind, "{}")

    @staticmethod
    def _what(ordinal: int) -> int:
        return (ordinal - 1) % len(SOURCE)

    def _line(self, n: int, *, again: bool) -> str:
        what = self._what(n)
        if what == RUDE:
            return f"[{n}] “Mày nên về nhà ngay đi,” Rin nói với Tomo ở {n}. ⟦{n}#1|Rn>Tm⟧"
        if what == LEFT or (what in (FIXED, REDONE) and not again):
            return f"[{n}] Mưa cứ rơi mãi on the street suốt đêm {n}{' nay' * again}."
        return f"[{n}] Mưa rơi suốt đêm trên con phố số {n}{' vắng' * again}."

    def _decide(self, n: int) -> dict[str, object]:
        if self._what(n) == FIXED:
            text = f"Ngọn đèn trong phòng số {n} tắt ngay sau đó."
            return {"ordinal": n, "action": "fix", "text": text, "reason": "sót tiếng Anh"}
        if self._what(n) == LEFT:  # mended, but not enough: the next round asks about it too
            text = f"Mưa vẫn cứ rơi on the street suốt đêm {n}."
            return {"ordinal": n, "action": "fix", "text": text, "reason": "chưa trôi chảy"}
        return {"ordinal": n, "action": "escalate", "reason": "để người đọc xem"}

    def copy(self, source: Path | None = None) -> Settings:
        """The translated library, or the one in ``source``, in a folder of its own."""
        to = self.tmp_path / f"copy{len(list(self.tmp_path.glob('copy*')))}"
        shutil.copytree(source or self.base.data_dir, to)
        return self.base.model_copy(update={"data_dir": to})

    def run(
        self,
        settings: Settings,
        cancel: threading.Event | None = None,
        go: Callable[..., object] = pipeline.run_auto,
    ) -> list[tuple[str, str]]:
        self.calls.clear()
        go(settings, self.vol, cancel=cancel)
        return list(self.calls)

    def stopped(self, settings: Settings, at: int) -> list[tuple[str, str]]:
        """What an automatic run asks when Stop is pressed during its ``at``-th call."""
        cancel = threading.Event()
        self.on_call = lambda nth: cancel.set() if nth == at else None
        with pytest.raises(Cancelled):
            self.run(settings, cancel)
        self.on_call = lambda _nth: None
        return list(self.calls)

    def outcome(self, settings: Settings) -> tuple[list[str], dict[str, object]]:
        """The lines as they are now, and the report but for its time."""
        with open_db(settings.db_path) as conn:
            ids = [s.id for s in repo.list_segments(conn, volume_id=self.vol)]
            trs = repo.get_translations(conn, ids)
        report = services.last_review_report(settings, self.vol).report
        assert report is not None
        return [trs[i].text for i in ids], report.model_dump(exclude={"ran_at", "read"})


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    return Desk(tmp_path, monkeypatch)


@pytest.mark.parametrize("depth", ["sample", "whole"])
def test_a_stop_anywhere_in_the_review_costs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, depth: str
) -> None:
    desk = Desk(tmp_path, monkeypatch, review_depth=depth)
    whole_run = desk.copy()
    asked = desk.run(whole_run)
    kinds = [kind for kind, _ in asked]
    # Both rounds of repair, the second translation, the repair after it, then the audit.
    assert Counter(kinds)["resolve"] == 3 * CHAPTERS and Counter(kinds)["redo"] == CHAPTERS
    assert kinds[-CHAPTERS:] == ["audit" if depth == "sample" else "read"] * CHAPTERS

    review = range(kinds.index("resolve") + 1, len(kinds))
    for at in review:
        settings = desk.copy()
        before = desk.stopped(settings, at)
        assert len(before) == at
        after = desk.run(settings)
        assert Counter(before + after) == Counter(asked), f"stopped at {at}, {kinds[at - 1]}"
        assert desk.outcome(settings) == desk.outcome(whole_run)


def test_a_killed_review_goes_on_too(desk: Desk) -> None:
    """No chance to store anything at the end: what each reply led to is stored with it."""
    asked = desk.run(desk.copy())
    kinds = [kind for kind, _ in asked]
    for at in [i for i, kind in enumerate(kinds, 1) if kind in ("resolve", "redo", "audit")]:
        settings, left = desk.copy(), desk.tmp_path / f"left{at}"

        def kill(nth: int, at: int = at, db: Path = settings.data_dir, to: Path = left) -> None:
            if nth == at:
                shutil.copytree(db, to)
                raise Killed

        desk.on_call = kill
        with pytest.raises(Killed):
            desk.run(settings)
        paid = desk.calls[: at - 1]  # the reply to the last one never came
        desk.on_call = lambda _nth: None
        after = desk.run(desk.copy(left))
        assert Counter(paid + after) == Counter(asked), f"killed at {at}, {kinds[at - 1]}"


@pytest.mark.parametrize("refine_mode", ["session", "editor", "both"])
def test_a_finished_run_pays_nobody_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refine_mode: str
) -> None:
    """The review's corrections are no new text for the steps before it, in either mode."""
    desk = Desk(tmp_path, monkeypatch, refine_mode=refine_mode, auto_review=True)
    automatic, by_step = desk.copy(), desk.copy()
    assert {"refine", "resolve", "redo"} <= {kind for kind, _ in desk.run(automatic)}
    assert {"refine", "resolve", "audit"} <= {k for k, _ in desk.run(by_step, go=pipeline.run)}
    assert desk.run(automatic) == []
    assert desk.run(by_step, go=pipeline.run) == []


def _edit_by_hand(desk: Desk, settings: Settings, line: int = FINE) -> Settings:
    with open_db(settings.db_path) as conn:
        seg = repo.list_segments(conn, volume_id=desk.vol)[line]
    services.edit_segment(settings, seg.id, "Mưa rơi cả đêm, tôi tự sửa.")
    return settings


def _edit_a_waiting_line(desk: Desk, settings: Settings) -> Settings:
    return _edit_by_hand(desk, settings, len(SOURCE) + REDONE)


def _note_a_word(desk: Desk, settings: Settings) -> Settings:
    with open_db(settings.db_path) as conn, transaction(conn):
        series = repo.get_volume(conn, desk.vol).series_id
        bible = load_bible(conn, series)
        bible.characters[0].notes = "Bạn học của Tomo."
        save_bible(conn, series, bible)
    return settings


def _other_model(_desk: Desk, settings: Settings) -> Settings:
    return settings.model_copy(
        update={"review": settings.translate.model_copy(update={"model": "deepseek-pro"})}
    )


@pytest.mark.parametrize("change", [_edit_by_hand, _note_a_word, _other_model])
def test_another_text_notebook_or_model_starts_the_review_anew(
    desk: Desk, change: Callable[[Desk, Settings], Settings]
) -> None:
    kinds = [kind for kind, _ in desk.run(desk.copy())]
    settings = desk.copy()
    desk.stopped(settings, len(kinds) - 1)  # all but the audit is done
    after = [kind for kind, _ in desk.run(change(desk, settings))]
    assert after.count("resolve") >= CHAPTERS


def test_a_hand_edit_of_a_line_waiting_for_its_new_translation_starts_anew(desk: Desk) -> None:
    kinds = [kind for kind, _ in desk.run(desk.copy())]
    settings = desk.copy()
    desk.stopped(settings, kinds.index("redo") + 1)  # the second chapter had no turn yet
    after = [kind for kind, _ in desk.run(_edit_a_waiting_line(desk, settings))]
    assert after.count("resolve") > CHAPTERS  # not only the round after the new translation
    assert "tôi tự sửa" in desk.outcome(settings)[0][len(SOURCE) + REDONE]


def test_an_edit_made_while_the_review_runs_is_not_taken_for_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(tmp_path, monkeypatch, auto_review=True)
    calls = len(desk.run(desk.copy(), go=pipeline.run))
    settings = desk.copy()

    def edit(nth: int) -> None:
        if nth == calls:
            _edit_by_hand(desk, settings)

    desk.on_call = edit
    desk.run(settings, go=pipeline.run)
    desk.on_call = lambda _nth: None
    again = Counter(kind for kind, _ in desk.run(settings, go=pipeline.run))
    assert again["refine"] == 1  # the scene of that line, as after any hand edit
    assert again["resolve"] >= CHAPTERS


def test_a_finding_dismissed_after_the_stop_is_not_paid_for(desk: Desk) -> None:
    kinds = [kind for kind, _ in desk.run(desk.copy())]
    settings = desk.copy()
    desk.stopped(settings, kinds.index("redo") + 1)
    with open_db(settings.db_path) as conn:
        waiting = repo.list_segments(conn, volume_id=desk.vol)[len(SOURCE) + REDONE]
        issues = repo.list_qa_issues(conn, volume_id=desk.vol)
        old = repo.get_translations(conn, [waiting.id])[waiting.id].text
        for issue in issues:
            if issue.segment_id == waiting.id:
                repo.resolve_qa_issue(conn, issue.id)
    [redo] = [asked for kind, asked in desk.run(settings) if kind == "redo"]
    assert f"[{waiting.ordinal}]" not in redo
    assert desk.outcome(settings)[0][len(SOURCE) + REDONE] == old


@pytest.mark.parametrize("broken", ["resolve", "audit"])
def test_a_review_the_model_did_not_answer_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    desk = Desk(tmp_path, monkeypatch, auto_review=True)
    settings = desk.copy()

    def refuse(_nth: int) -> None:
        if desk.calls[-1][0] == broken:
            raise RefusalError("no")

    desk.on_call = refuse
    desk.run(settings, go=pipeline.run)
    desk.on_call = lambda _nth: None
    assert broken in {kind for kind, _ in desk.run(settings, go=pipeline.run)}
    assert desk.run(settings, go=pipeline.run) == []


def test_a_check_switched_on_again_is_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = Desk(tmp_path, monkeypatch, auto_review=True)
    settings = desk.copy()
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, desk.vol).series_id
        repo.set_qa_rule(conn, series, "english", on=False)
    desk.run(settings, go=pipeline.run)
    with open_db(settings.db_path) as conn:
        repo.set_qa_rule(conn, series, "english", on=True)
    assert "resolve" in {kind for kind, _ in desk.run(settings, go=pipeline.run)}


def test_a_review_asked_for_by_hand_is_always_done(desk: Desk) -> None:
    settings = desk.copy()
    desk.run(settings)
    desk.calls.clear()
    services.auto_review(settings, desk.vol, run_editor=False)
    services.auto_review(settings, desk.vol, run_editor=False)
    assert [kind for kind, _ in desk.calls].count("resolve") == 2 * CHAPTERS


def _rude(desk: Desk, settings: Settings) -> list[repo.SegmentRow]:
    """The lines whose pronouns stay wrong, one in each chapter."""
    with open_db(settings.db_path) as conn:
        lines = repo.list_segments(conn, volume_id=desk.vol)
    return [s for i, s in enumerate(lines) if i % len(SOURCE) == RUDE]


def _pronouns_asked(desk: Desk, settings: Settings) -> list[str]:
    asked = desk.run(settings, go=pipeline.run)
    return [question.splitlines()[0] for kind, question in asked if kind == "pronoun"]


def test_a_changed_line_does_not_have_the_other_pronouns_asked_again(desk: Desk) -> None:
    settings = desk.copy()
    assert len(_pronouns_asked(desk, settings)) == CHAPTERS
    first, second = _rude(desk, settings)
    services.edit_segment(settings, first.id, "“Cậu nên về nhà ngay đi,” Rin nói với Tomo.")
    assert _pronouns_asked(desk, settings) == []
    # Another machine text of a line that is still wrong is a new question: that line's alone.
    with open_db(settings.db_path) as conn, transaction(conn):
        conn.execute(
            "UPDATE translation SET text = replace(text, 'ngay', 'luôn') WHERE segment_id = ?",
            (second.id,),
        )
    [question] = _pronouns_asked(desk, settings)
    assert re.findall(r"\[(\d+)\]", question) == [str(second.ordinal)]


@pytest.mark.parametrize("ending", ["stop", "refused"])
def test_only_pronouns_without_an_answer_are_asked_on_the_next_run(desk: Desk, ending: str) -> None:
    """Stopped in the second chapter, or refused there: the first one was answered and paid for."""
    settings = desk.copy()
    cancel = threading.Event()

    def second_chapter(_nth: int) -> None:
        kinds = [kind for kind, _ in desk.calls]
        if kinds.count("pronoun") == 2 and kinds[-1] == "pronoun":
            if ending == "refused":
                raise RefusalError("no")
            cancel.set()
            raise Cancelled

    desk.on_call = second_chapter
    with contextlib.suppress(Cancelled):
        desk.run(settings, cancel, go=pipeline.run)
    assert [kind for kind, _ in desk.calls].count("pronoun") == 2
    desk.on_call = lambda _nth: None
    assert len(_pronouns_asked(desk, settings)) == 1
    assert _pronouns_asked(desk, settings) == []


def test_pronouns_asked_by_an_older_version_are_not_paid_for_again(desk: Desk) -> None:
    """Up to 0.6.2 the pipeline kept one digest of all the lines it had asked about."""
    settings = desk.copy()
    _pronouns_asked(desk, settings)
    ids = sorted(s.id for s in _rude(desk, settings))
    with open_db(settings.db_path) as conn, transaction(conn):
        trs = repo.get_translations(conn, ids)
        state = hashlib.sha256("\x1e".join(f"{i}\x1f{trs[i].text}" for i in ids).encode())
        payload = {"state": state.hexdigest()[:24]}
        repo.add_event(conn, volume_id=desk.vol, kind="pipeline.pronoun_fixed", payload=payload)
    assert _pronouns_asked(desk, settings) == []
