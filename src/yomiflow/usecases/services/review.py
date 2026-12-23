"""Editing passes over a translated volume: refine and the AI review (ADR-0006, ADR-0023)."""

from __future__ import annotations

import threading
from typing import Literal

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate import reviewer as ai_reviewer
from yomiflow.engines.translate.budget import REASONING_RESERVE
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RefineMode, RunStats
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.services.app_settings import review_model
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    volume_budget,
)

REFINE_TEMPERATURE = 0.3
REFINE_MAX_OUTPUT = 8_000
REVIEW_MAX_OUTPUT = 4_000  # consistency and audit replies: short JSON


@_locked
def refine(
    settings: Settings,
    volume_id: int,
    *,
    chapter_ids: list[int] | None = None,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    force: bool = False,
    mode: RefineMode | None = None,
    policy: Literal["all", "flagged", "dialogue"] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Diff-only editorial pass. ``session`` reuses the cached translation sessions with the
    Phase 2 model; ``editor`` sends EN+VI to ``model`` (default ``review`` or ``prescan_reduce``).
    Defaults to ``settings.refine_mode``."""
    effective_mode: RefineMode = mode or settings.refine_mode
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    # Session mode must use the translating model: the provider cache is per model.
    choice = model or (
        settings.translate if effective_mode == "session" else review_model(settings)
    )
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước biên tập")
    notice = RetryNotice(progress)
    eng = Translator(
        settings.db_path,
        runner=make_runner(choice, settings, volume_id, budget, notice),
        model=choice.model,
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=thinking or settings.thinking,
        # A diff-only edit at T=1.0 invited gratuitous rewrites (a tôi→tớ drift in a blind review).
        temperature=min(settings.temperature, REFINE_TEMPERATURE),
        # Diff-only replies measured ≤2.4k tokens; a lower cap stops a looping reply sooner.
        max_output_tokens=(
            settings.max_output_tokens
            if (thinking or settings.thinking) != "off"
            else min(settings.max_output_tokens, REFINE_MAX_OUTPUT)
        ),
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    stats = eng.refine_volume(
        volume_id,
        chapter_ids=chapter_ids,
        force=force,
        mode=effective_mode,
        policy=policy or settings.refine_policy,
    )
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id)
    return stats


def _review_cap(settings: Settings, answer: int, thinking: Thinking) -> int:
    """Output cap of a review call: ``answer`` tokens plus room for reasoning, which counts
    against the same cap; never above the user's own ``max_output_tokens``."""
    return min(settings.max_output_tokens, answer + REASONING_RESERVE.get(thinking, 0))


@_locked
def auto_review(
    settings: Settings,
    volume_id: int,
    *,
    run_editor: bool = True,
    resolve_issues: bool = True,
    check_consistency: bool = True,
    score_audit: bool = True,
    max_rounds: int = 2,
    model: ModelChoice | None = None,
    thinking: Thinking | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> ai_reviewer.AuditReport:
    """Autonomous AI review: optional editor refine → bounded Auto-Resolve → consistency → audit.

    Runs under ``volume_lock`` and ``volume_budget`` (ADR-0023), never overwrites ``human_locked``.
    """
    choice = model or review_model(settings)
    if choice.model.endswith(":free"):
        raise _free_refused(ProviderError, choice, "bước tổng duyệt AI")
    eff_thinking = thinking or settings.thinking
    editor_edits = 0
    if run_editor:
        if progress is not None:
            progress(0.05, "biên tập độc lập")
        with open_db(settings.db_path) as conn:
            budget = volume_budget(conn, settings, volume_id)
        notice = RetryNotice(progress)
        eng = Translator(
            settings.db_path,
            runner=make_runner(choice, settings, volume_id, budget, notice),
            model=choice.model,
            concurrency=settings.concurrency,
            session_cap=settings.session_token_cap,
            thinking=eff_thinking,
            temperature=min(settings.temperature, REFINE_TEMPERATURE),
            max_output_tokens=(
                settings.max_output_tokens
                if eff_thinking != "off"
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
    runner = make_runner(choice, settings, volume_id, budget, notice)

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

    if progress is not None:
        progress(0.84, "chấm điểm chất lượng")
    report = ai_reviewer.audit_volume_quality(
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
        progress=((lambda f, m: progress(0.84 + 0.16 * f, m)) if progress is not None else None),
        cancel=cancel,
    )
    return report


@_locked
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
    eff_thinking = thinking or settings.thinking
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    notice = RetryNotice(progress)
    runner = make_runner(choice, settings, volume_id, budget, notice)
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


def last_review_report(settings: Settings, volume_id: int) -> ai_reviewer.ReviewReportView:
    """Latest AI quality audit report and recent auto-fix/dismiss/escalate actions."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        return ai_reviewer.load_review_report(conn, volume_id)
