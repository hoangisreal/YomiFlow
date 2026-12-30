"""Editing passes over a translated volume: refine and the AI review (ADR-0006, ADR-0023)."""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate import audit as ai_audit
from yomiflow.engines.translate import reviewer as ai_reviewer
from yomiflow.engines.translate.answers import ScenesRead
from yomiflow.engines.translate.budget import REASONING_RESERVE
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.reading import ReadResult, ReviewDepth, read_volume
from yomiflow.engines.translate.reviewer import ResolveState
from yomiflow.engines.translate.state import EditMode, RefinePolicy, RunStats
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.config import ModelChoice, Settings, effort_for
from yomiflow.usecases.services.app_settings import review_model
from yomiflow.usecases.services.cycle import (
    CycleState,
    CycleStep,
    cycle_key,
    hand_edits,
    load_cycle,
    save_cycle,
)
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.quality import _checked_if_cut_short
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    volume_budget,
)
from yomiflow.usecases.services.translation import MAX_REDO_LINES, redo_segments

logger = logging.getLogger(__name__)

REFINE_TEMPERATURE = 0.3
REFINE_MAX_OUTPUT = 8_000
SESSION_SHARE = 0.75  # of the bar in "both": the second pass has a few scenes only
REVIEW_MAX_OUTPUT = 4_000  # consistency and audit replies: short JSON
READ_MAX_OUTPUT = 6_000  # 40 lines, a corrected line for each wrong one


def _refiner(
    settings: Settings,
    volume_id: int,
    choice: ModelChoice,
    budget: Budget,
    level: Thinking,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> Translator:
    """The engine of one editing pass by ``choice``."""
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước biên tập")
    notice = RetryNotice(progress)
    return Translator(
        settings.db_path,
        runner=make_runner(choice, settings, volume_id, budget, notice, cancel=cancel),
        model=choice.model,
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=level,
        # A diff-only edit at T=1.0 invited gratuitous rewrites (a tôi→tớ drift in a blind review).
        temperature=min(settings.temperature, REFINE_TEMPERATURE),
        # Diff-only replies measured ≤2.4k tokens; a lower cap stops a looping reply sooner.
        max_output_tokens=(
            settings.max_output_tokens
            if level != "off"
            else min(settings.max_output_tokens, REFINE_MAX_OUTPUT)
        ),
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )


def _part(progress: Progress | None, start: float, end: float) -> Progress | None:
    """``progress`` of a pass that fills only this part of the bar."""
    if progress is None:
        return None
    return lambda frac, detail: progress(start + (end - start) * frac, detail)


@_locked
@_checked_if_cut_short
def refine(
    settings: Settings,
    volume_id: int,
    *,
    chapter_ids: list[int] | None = None,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    force: bool = False,
    mode: EditMode | None = None,
    policy: RefinePolicy | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Diff-only editorial pass. ``session`` reuses the cached translation sessions with the
    Phase 2 model; ``editor`` sends EN+VI to ``model`` (default ``review`` or ``prescan_reduce``).
    ``both``: ``session``, then ``editor`` on the scenes that still have an open finding, so
    ``policy`` is about the first of the two. Defaults to ``settings.refine_mode``."""
    how: EditMode = mode or settings.refine_mode
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
        lang = repo.get_volume(conn, volume_id).source_lang
    level = thinking or effort_for(settings, "refine")
    # Session mode must use the translating model: the provider cache is per model.
    own = model if model is not None and how == "session" else settings.translate
    editor = model or review_model(settings)
    stats, after = RunStats(), None
    second = None
    if how != "session":  # built first: one that cannot run is refused before anything is paid
        rest = _part(progress, SESSION_SHARE, 1.0) if how == "both" else progress
        second = _refiner(settings, volume_id, editor, budget, level, rest, cancel)
    if how != "editor":
        half = _part(progress, 0.0, SESSION_SHARE) if how == "both" else progress
        eng = _refiner(settings, volume_id, own, budget, level, half, cancel)
        after = eng.refine_tag("session", "ja" if lang == "ja" else "en")
        stats = eng.refine_volume(
            volume_id,
            chapter_ids=chapter_ids,
            force=force,
            mode="session",
            policy=policy or settings.refine_policy,
        )
        with open_db(settings.db_path) as conn:
            run_qa(conn, volume_id)  # also records what the model saw but could not fix
    if second is not None:
        edited = second.refine_volume(
            volume_id,
            chapter_ids=chapter_ids,
            force=force,
            mode="editor",
            policy="findings" if how == "both" else policy or settings.refine_policy,
            after=after,
        )
        stats = stats.plus(edited)
        with open_db(settings.db_path) as conn:
            run_qa(conn, volume_id)
    return stats


def _review_cap(settings: Settings, answer: int, thinking: Thinking) -> int:
    """Output cap of a review call: ``answer`` tokens plus room for reasoning, which counts
    against the same cap; never above the user's own ``max_output_tokens``."""
    return min(settings.max_output_tokens, answer + REASONING_RESERVE.get(thinking, 0))


def read_cap(settings: Settings, thinking: Thinking) -> int:
    """Output limit for one part of a whole read: a line of JSON for each error it lists."""
    return _review_cap(settings, READ_MAX_OUTPUT, thinking)


def _redo_ids(conn: sqlite3.Connection, volume_id: int) -> list[int]:
    """Lines whose QA findings are still open and can be redone (bounded, de-duplicated)."""
    found: list[int] = []
    for issue in repo.list_qa_issues(conn, volume_id=volume_id):
        if (
            issue.segment_id is None
            or issue.code in ai_reviewer.SKIP_RESOLVE_CODES
            or issue.segment_id in found
        ):
            continue
        found.append(issue.segment_id)
        if len(found) >= MAX_REDO_LINES:
            break
    return found


@dataclass(frozen=True)
class _Options:
    """What :func:`auto_review` was asked to do."""

    run_editor: bool
    resolve_issues: bool
    check_consistency: bool
    score_audit: bool
    max_rounds: int
    redo_rounds: int
    auto_cycle: bool


@dataclass
class _Cycle:
    """One AI review, step by step; ``state`` is stored whenever something paid for is done."""

    settings: Settings
    volume_id: int
    choice: ModelChoice
    thinking: Thinking
    editor_thinking: Thinking
    whole: bool  # read every line instead of scoring a sample
    options: _Options
    state: CycleState
    rest_of: ai_audit.AuditReport | None  # its reading is all that is left to do
    progress: Progress | None
    cancel: threading.Event | None

    def __post_init__(self) -> None:
        with open_db(self.settings.db_path) as conn:
            self.budget = volume_budget(conn, self.settings, self.volume_id)
            self.read = ScenesRead(conn, self.volume_id)
        self.runner = make_runner(
            self.choice,
            self.settings,
            self.volume_id,
            self.budget,
            RetryNotice(self.progress),
            cancel=self.cancel,
        )
        self.lock = threading.Lock()
        self.start = 0.5 if self.options.run_editor else 0.05  # of the bar: the first repair

    def run(self) -> ai_audit.AuditReport:
        try:
            return self._run()
        except BaseException:
            if self.rest_of is None:
                try:
                    self._save()
                except Exception as exc:  # what ended the review is what the user has to see
                    logger.warning("chưa lưu được tiến độ rà soát: %s", exc)
            raise

    def _run(self) -> ai_audit.AuditReport:
        steps: dict[CycleStep, Callable[[], CycleStep]] = {
            "edit": self._edit,
            "resolve": self._resolve,
            "redo": self._redo,
            "recheck": self._recheck,
            "consistency": self._consistency,
        }
        while (step := steps.get(self.state.step)) is not None:
            if self.cancel is not None and self.cancel.is_set():
                raise Cancelled
            self.state.step = step()
            self._save()
        report = self._audit()
        if self.rest_of is None:
            self.state.step = "done"
            self._save()
        return report

    def _save(self) -> None:
        # The workers of the second translation call this too.
        with self.lock, open_db(self.settings.db_path) as conn:
            save_cycle(conn, self.volume_id, self.state, self.read)

    def _say(self, frac: float, detail: str) -> None:
        if self.progress is not None:
            self.progress(frac, detail)

    def _bar(self, start: float, span: float, prefix: str = "") -> Progress | None:
        """A step's own progress, as its part of the bar."""
        if self.progress is None:
            return None
        return lambda frac, detail: self._say(start + span * frac, prefix + detail)

    def _edit(self) -> CycleStep:
        if self.options.run_editor:
            self._say(0.05, "biên tập độc lập")
            bar = self._bar(0.05, 0.45, "biên tập: ")
            editor = _refiner(
                self.settings,
                self.volume_id,
                self.choice,
                self.budget,
                self.editor_thinking,
                bar,
                self.cancel,
            )
            stats = editor.refine_volume(self.volume_id, mode="editor")
            self.state.editor_edits = stats.edits_accepted
            self._save()
            with open_db(self.settings.db_path) as conn:
                run_qa(conn, self.volume_id)
                self.read = ScenesRead(conn, self.volume_id)
        return "resolve"

    def _repair(self, start: float, span: float, rounds: int) -> None:
        self._say(start, "tự xử lý cảnh báo QA")
        actions, rejected, rounds_run = ai_reviewer.resolve_open_issues(
            self.settings.db_path,
            self.runner,
            self.choice.model,
            self.volume_id,
            max_rounds=rounds,
            thinking=self.thinking,
            max_output_tokens=_review_cap(self.settings, REFINE_MAX_OUTPUT, self.thinking),
            concurrency=self.settings.concurrency,
            progress=self._bar(start, span, "tự sửa: "),
            cancel=self.cancel,
            state=self.state.resolve,
            save=self._save,
        )
        self.state.actions += actions
        self.state.rejected += rejected
        self.state.rounds_run += rounds_run
        self.state.unanswered |= self.state.resolve.unanswered
        self.state.resolve = ResolveState()

    def _resolve(self) -> CycleStep:
        if self.options.resolve_issues:
            self._repair(self.start, 0.25, self.options.max_rounds)
        return "redo"

    def _redo(self) -> CycleStep:
        """Translate the lines whose findings remain, unless that was done often enough."""
        state = self.state
        with open_db(self.settings.db_path) as conn:
            if state.redo:  # stopped in the middle: some lines may have their new text
                run_qa(conn, self.volume_id, segment_ids=list(state.redo))
            elif state.redo_rounds < self.options.redo_rounds:
                before = repo.newest_attempts(conn, self.volume_id)
                ids = _redo_ids(conn, self.volume_id)
                state.redo = {i: before.get(i, (0, False))[0] for i in ids}
        if not state.redo:
            return "consistency"
        self._save()
        with open_db(self.settings.db_path) as conn:  # not what the reader dismissed meanwhile
            flagged = {i.segment_id for i in repo.list_qa_issues(conn, volume_id=self.volume_id)}
        redone = self._redone()
        if left := [i for i in state.redo if i not in redone and i in flagged]:
            self._say(self.start + 0.25, "dịch lại dòng còn lỗi QA")
            redo_segments(
                self.settings,
                self.volume_id,
                left,
                budget=self.budget,
                progress=self._scene_redone,
                cancel=self.cancel,
            )
        written = sum(self._redone().values())
        state.redo = {}
        state.redo_rounds += 1
        state.redo_written += written
        return "recheck" if written else "consistency"

    def _scene_redone(self, frac: float, detail: str) -> None:
        self._save()  # the refine passes have read the scene, though it has another text now
        self._say(self.start + 0.25 + self._redo_span * frac, detail)

    def _redone(self) -> dict[int, bool]:
        """The lines of this pass that were answered, and whether the answer was taken."""
        with open_db(self.settings.db_path) as conn:
            newest = repo.newest_attempts(conn, self.volume_id)
        return {
            i: newest[i][1]
            for i, before in self.state.redo.items()
            if i in newest and newest[i][0] != before
        }

    @property
    def _redo_span(self) -> float:
        return 0.02 if self.options.run_editor else 0.15

    def _recheck(self) -> CycleStep:
        span = 0.01 if self.options.run_editor else 0.08
        self._repair(self.start + 0.25 + self._redo_span, span, 1)
        return "redo"

    def _consistency(self) -> CycleStep:
        if self.options.check_consistency:
            self._say(0.78, "rà nhất quán toàn tập")
            self.state.findings = ai_reviewer.review_volume_consistency(
                self.settings.db_path,
                self.runner,
                self.choice.model,
                self.volume_id,
                thinking=self.thinking,
                max_output_tokens=_review_cap(self.settings, REVIEW_MAX_OUTPUT, self.thinking),
            )
        return "audit"

    def _audit(self) -> ai_audit.AuditReport:
        read: ReadResult | None = None
        if self.whole:
            self._say(0.8, "đọc soát cả tập")
            read = read_volume(
                self.settings.db_path,
                self.runner,
                self.choice.model,
                self.volume_id,
                thinking=self.thinking,
                max_output_tokens=read_cap(self.settings, self.thinking),
                concurrency=self.settings.concurrency,
                progress=self._bar(0.8, 0.2),
                cancel=self.cancel,
            )
            if self.rest_of is not None:
                return ai_audit.add_rest_of_reading(self.settings.db_path, self.rest_of, read)
        else:
            self._say(0.84, "chấm điểm chất lượng")
        state = self.state
        return ai_audit.audit_volume_quality(
            self.settings.db_path,
            self.runner,
            self.choice.model,
            self.volume_id,
            thinking=self.thinking,
            max_output_tokens=_review_cap(self.settings, REVIEW_MAX_OUTPUT, self.thinking),
            concurrency=self.settings.concurrency,
            rounds_run=state.rounds_run,
            editor_edits=state.editor_edits,
            actions=state.actions,
            rejected=state.rejected,
            consistency_findings=state.findings,
            score_with_llm=self.options.score_audit,
            auto_cycle=self.options.auto_cycle,
            redo_rounds=state.redo_rounds,
            redo_written=state.redo_written,
            read=read,
            progress=self._bar(0.84, 0.16),
            cancel=self.cancel,
        )


@_locked
@_checked_if_cut_short
def auto_review(
    settings: Settings,
    volume_id: int,
    *,
    run_editor: bool = True,
    resolve_issues: bool = True,
    check_consistency: bool = True,
    score_audit: bool = True,
    max_rounds: int = 2,
    redo_rounds: int = 0,
    auto_cycle: bool = False,
    only_if_changed: bool = False,
    depth: ReviewDepth | None = None,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ai_audit.AuditReport:
    """Autonomous AI review: optional editor refine → bounded Auto-Resolve → consistency → audit.

    Runs under ``volume_lock`` and ``volume_budget`` (ADR-0023), never overwrites ``human_locked``.
    ``redo_rounds`` (ADR-0025) adds bounded passes that translate the lines whose findings
    remain, each followed by one Auto-Resolve round; the audit is still written once.
    ``depth`` (default ``settings.review_depth``): score a sample, or read every line and report
    what is wrong without changing it.

    A review that was stopped goes on where it was when the same one is asked for and no line was
    rewritten since. A finished one starts anew, or with ``only_if_changed`` gives its report.
    """
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tổng duyệt AI")
    options = _Options(
        run_editor=run_editor,
        resolve_issues=resolve_issues,
        check_consistency=check_consistency,
        score_audit=score_audit,
        max_rounds=max_rounds,
        redo_rounds=redo_rounds,
        auto_cycle=auto_cycle,
    )
    eff_thinking = thinking or effort_for(settings, "review")
    editor_thinking = thinking or effort_for(settings, "refine")
    whole = score_audit and (depth or settings.review_depth) == "whole"
    with open_db(settings.db_path) as conn:
        asked = {
            **asdict(options),
            "whole": whole,
            "model": str(choice),
            "thinking": eff_thinking,
            "editor_thinking": editor_thinking,
        }
        key = cycle_key(conn, volume_id, asked)
        hand = hand_edits(conn, volume_id)
        last = load_cycle(conn, volume_id)
        if last is not None and last.key != key:
            last = None
        if only_if_changed and last is not None and last.step == "done":
            report = ai_audit.load_review_report(conn, volume_id).report
            # What the model did not answer is asked again.
            answered = not last.unanswered and report is not None and not report.chapters_unscored
            if report is not None and answered and not _left_to_read(report):
                return report
    rest_of = None
    if last is None or last.step == "done":
        last = CycleState(key=key, hand=hand)
        rest_of = _unfinished_reading(settings, volume_id) if auto_cycle and whole else None
        if rest_of is not None:  # the steps before the reading are done and paid for
            last.step = "audit"
    return _Cycle(
        settings=settings,
        volume_id=volume_id,
        choice=choice,
        thinking=eff_thinking,
        editor_thinking=editor_thinking,
        whole=whole,
        options=options,
        state=last,
        rest_of=rest_of,
        progress=progress,
        cancel=cancel,
    ).run()


@_locked
@_checked_if_cut_short
def resolve_issues(
    settings: Settings,
    volume_id: int,
    *,
    max_rounds: int = 2,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[ai_reviewer.ResolvedAction], int, int]:
    """Run only the bounded Auto-Resolve QA loop over open findings (ADR-0023)."""
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tự xử lý cảnh báo QA")
    eff_thinking = thinking or effort_for(settings, "review")
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    runner = make_runner(choice, settings, volume_id, budget, notice, cancel=cancel)
    return ai_reviewer.resolve_open_issues(
        settings.db_path,
        runner,
        choice.model,
        volume_id,
        max_rounds=max_rounds,
        thinking=eff_thinking,
        max_output_tokens=_review_cap(settings, REFINE_MAX_OUTPUT, eff_thinking),
        concurrency=settings.concurrency,
        progress=progress,
        cancel=cancel,
    )


def last_review_report(settings: Settings, volume_id: int) -> ai_audit.ReviewReportView:
    """Latest AI quality audit report and recent auto-fix/dismiss/escalate actions."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        return ai_audit.load_review_report(conn, volume_id)


def _moment(value: str) -> datetime:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _latest_cycle(settings: Settings, volume_id: int) -> ai_audit.AuditReport | None:
    """The newest audit, when it came from the automatic mode and no line was rewritten since."""
    with open_db(settings.db_path) as conn:
        latest = repo.latest_event(conn, volume_id=volume_id, kind=ai_audit.AUDIT_EVENT)
        if latest is None:
            return None
        report = ai_audit.AuditReport.model_validate(latest)
        if not report.auto_cycle:
            return None
        segs = repo.list_segments(conn, volume_id=volume_id)
        trs = repo.get_translations(conn, [s.id for s in segs])
    if not trs:
        return None
    newest = max(_moment(t.updated_at) for t in trs.values())
    return report if _moment(report.ran_at) >= newest else None


def _left_to_read(report: ai_audit.AuditReport) -> bool:
    return report.read is not None and not report.read.complete and not report.read.stuck


def _unfinished_reading(settings: Settings, volume_id: int) -> ai_audit.AuditReport | None:
    report = _latest_cycle(settings, volume_id)
    return report if report is not None and _left_to_read(report) else None


def auto_cycle_current(settings: Settings, volume_id: int) -> bool:
    """The automatic mode has nothing left to review: neither lines rewritten since its newest
    audit, nor parts of the volume that its reading did not get to.

    Both the automatic pipeline and the automatic series queue skip a review cycle that is
    already current, so a stop-and-continue run does not pay for the audit again (ADR-0025).
    """
    report = _latest_cycle(settings, volume_id)
    return report is not None and not _left_to_read(report)
