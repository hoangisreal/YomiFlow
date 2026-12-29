"""Editing passes over a translated volume: refine and the AI review (ADR-0006, ADR-0023)."""

from __future__ import annotations

import sqlite3
import threading
from datetime import UTC, datetime

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate import audit as ai_audit
from yomiflow.engines.translate import reviewer as ai_reviewer
from yomiflow.engines.translate.budget import REASONING_RESERVE
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.reading import ReadResult, ReviewDepth, read_volume
from yomiflow.engines.translate.state import EditMode, RefinePolicy, RunStats
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.config import ModelChoice, Settings, effort_for
from yomiflow.usecases.services.app_settings import review_model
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
    """
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tổng duyệt AI")
    eff_thinking = thinking or effort_for(settings, "review")
    whole = score_audit and (depth or settings.review_depth) == "whole"
    unfinished = _unfinished_reading(settings, volume_id) if auto_cycle and whole else None
    if unfinished is not None:  # the steps before the reading are done and paid for
        run_editor = resolve_issues = check_consistency = False
        redo_rounds = 0
    editor_edits = 0
    if run_editor:
        if progress is not None:
            progress(0.05, "biên tập độc lập")
        with open_db(settings.db_path) as conn:
            budget = volume_budget(conn, settings, volume_id)
        notice = RetryNotice(progress)
        level = thinking or effort_for(settings, "refine")
        eng = Translator(
            settings.db_path,
            runner=make_runner(choice, settings, volume_id, budget, notice, cancel=cancel),
            model=choice.model,
            concurrency=settings.concurrency,
            session_cap=settings.session_token_cap,
            thinking=level,
            temperature=min(settings.temperature, REFINE_TEMPERATURE),
            max_output_tokens=(
                settings.max_output_tokens
                if level != "off"
                else min(settings.max_output_tokens, REFINE_MAX_OUTPUT)
            ),
            offpeak_only=settings.offpeak_only,
            progress=(
                (lambda f, m: notice.report(0.05 + 0.45 * f, f"biên tập: {m}"))
                if progress is not None
                else None
            ),
            cancel=cancel,
        )
        st = eng.refine_volume(volume_id, mode="editor")
        editor_edits = st.edits_accepted
        with open_db(settings.db_path) as conn:
            run_qa(conn, volume_id)

    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    runner = make_runner(choice, settings, volume_id, budget, notice, cancel=cancel)

    actions: list[ai_reviewer.ResolvedAction] = []
    rejected = rounds_run = 0
    if resolve_issues:
        if progress is not None:
            progress(0.5 if run_editor else 0.05, "tự xử lý cảnh báo QA")
        actions, rejected, rounds_run = ai_reviewer.resolve_open_issues(
            settings.db_path,
            runner,
            choice.model,
            volume_id,
            max_rounds=max_rounds,
            thinking=eff_thinking,
            max_output_tokens=_review_cap(settings, REFINE_MAX_OUTPUT, eff_thinking),
            progress=(
                (lambda f, m: progress((0.5 if run_editor else 0.05) + 0.25 * f, f"tự sửa: {m}"))
                if progress is not None
                else None
            ),
            cancel=cancel,
        )

    redo_rounds_run = redo_written = 0
    if redo_rounds > 0:
        redo_start = (0.5 if run_editor else 0.05) + 0.25
        redo_span = 0.15 if not run_editor else 0.02
        resolve_span = 0.08 if not run_editor else 0.01
        for _ in range(redo_rounds):
            if cancel is not None and cancel.is_set():
                raise Cancelled
            with open_db(settings.db_path) as conn:
                ids = _redo_ids(conn, volume_id)
            if not ids:
                break
            if progress is not None:
                progress(redo_start, "dịch lại dòng còn lỗi QA")
            st = redo_segments(
                settings,
                volume_id,
                ids,
                budget=budget,
                progress=(
                    (lambda f, m: progress(redo_start + redo_span * f, m))
                    if progress is not None
                    else None
                ),
                cancel=cancel,
            )
            redo_rounds_run += 1
            redo_written += st.segments_written
            if st.segments_sent == 0 or st.segments_written == 0:
                break
            if progress is not None:
                progress(redo_start + redo_span, "tự xử lý cảnh báo QA")
            more, rej, rounds = ai_reviewer.resolve_open_issues(
                settings.db_path,
                runner,
                choice.model,
                volume_id,
                max_rounds=1,
                thinking=eff_thinking,
                max_output_tokens=_review_cap(settings, REFINE_MAX_OUTPUT, eff_thinking),
                progress=(
                    (
                        lambda f, m: progress(
                            redo_start + redo_span + resolve_span * f, f"tự sửa: {m}"
                        )
                    )
                    if progress is not None
                    else None
                ),
                cancel=cancel,
            )
            actions.extend(more)
            rejected += rej
            rounds_run += rounds

    consistency_findings: list[ai_reviewer.ConsistencyFinding] = []
    if check_consistency:
        if progress is not None:
            progress(0.78, "rà nhất quán toàn tập")
        consistency_findings = ai_reviewer.review_volume_consistency(
            settings.db_path,
            runner,
            choice.model,
            volume_id,
            thinking=eff_thinking,
            max_output_tokens=_review_cap(settings, REVIEW_MAX_OUTPUT, eff_thinking),
        )

    read: ReadResult | None = None
    if whole:
        if progress is not None:
            progress(0.8, "đọc soát cả tập")
        read = read_volume(
            settings.db_path,
            runner,
            choice.model,
            volume_id,
            thinking=eff_thinking,
            max_output_tokens=read_cap(settings, eff_thinking),
            concurrency=settings.concurrency,
            progress=((lambda f, m: progress(0.8 + 0.2 * f, m)) if progress is not None else None),
            cancel=cancel,
        )
        if unfinished is not None:
            return ai_audit.add_rest_of_reading(settings.db_path, unfinished, read)
    elif progress is not None:
        progress(0.84, "chấm điểm chất lượng")
    report = ai_audit.audit_volume_quality(
        settings.db_path,
        runner,
        choice.model,
        volume_id,
        thinking=eff_thinking,
        max_output_tokens=_review_cap(settings, REVIEW_MAX_OUTPUT, eff_thinking),
        rounds_run=rounds_run,
        editor_edits=editor_edits,
        actions=actions,
        rejected=rejected,
        consistency_findings=consistency_findings,
        score_with_llm=score_audit,
        auto_cycle=auto_cycle,
        redo_rounds=redo_rounds_run,
        redo_written=redo_written,
        read=read,
        progress=((lambda f, m: progress(0.84 + 0.16 * f, m)) if progress is not None else None),
        cancel=cancel,
    )
    return report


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
