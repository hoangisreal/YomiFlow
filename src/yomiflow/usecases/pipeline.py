"""One button, one cost question: read ahead → translate → fix pronouns → edit → check.

The desktop app's main flow (ADR-0013): the reader confirms the cost once and the steps run in
the background. Each step is the existing use case with its own volume lock and
``volume_budget``, so the spend cap holds across the whole run and a step that is already done
costs nothing (Phase 1 checkpoints, the translation cache, refine's per-scene tags). Progress
messages read
``"<n>/<total> <step>: <detail>"`` so the page can show the step list without a new column.

Two modes (ADR-0025): :func:`run` stops for the reader's notebook review and leaves the AI
review to the reader's settings; :func:`run_auto` never stops, approves the notebook itself,
and ends with a bounded AI review/redo cycle over the QA findings that remain. Both share the
steps, checkpoints and progress protocol.

Known limits: each step takes the volume lock on its own (a CLI run can slip in between and
the next step then fails, at no cost); repair/fallback calls made inside a later step are
counted under "translate" in :func:`step_costs`.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Collection
from typing import Literal

from pydantic import BaseModel

from yomiflow.engines.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.engines.translate.reviewer import AuditReport
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import LLMError
from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.profiles import PLAN_KINDS, vendor_of
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.estimate import SECONDS_PER_KTOK, is_local, phase2_cost


class PipelineError(StoreError):
    """The run stopped on purpose (a partial bible); the message says what to do."""


Step = Literal["prescan", "translate", "pronoun-fix", "refine", "qa"]
RunMode = Literal["pipeline", "auto"]
STEPS: tuple[Step, ...] = ("prescan", "translate", "pronoun-fix", "refine", "qa")
SAMPLE_STEPS: tuple[Step, ...] = ("prescan", "translate", "qa")  # a trial chapter (run())
LABELS: dict[Step, str] = {
    "prescan": "Đọc trước",
    "translate": "Dịch",
    "pronoun-fix": "Soát xưng hô",
    "refine": "Biên tập lại",
    "qa": "Soát lỗi",
}
# Share of the progress bar per step, from measured run times (docs/BENCHMARK.md).
_WEIGHT: dict[Step, float] = {
    "prescan": 0.12,
    "translate": 0.6,
    "pronoun-fix": 0.08,
    "refine": 0.17,
    "qa": 0.03,
}
# Automatic mode: the check step also carries the AI review and the bounded redo pass.
AUTO_WEIGHT: dict[Step, float] = {
    "prescan": 0.1,
    "translate": 0.45,
    "pronoun-fix": 0.07,
    "refine": 0.15,
    "qa": 0.23,
}
# fix-pronouns + refine session cost ≈ 0.65 times the translation itself (BENCHMARK: $0.033 vs
# $0.051 on benchmark ch.1, $0.023 vs $0.036 on ch.3); the range covers book-to-book spread.
# Of the 0.65: refine reads and rewrites more than the pronoun fix (BENCHMARK $0.036 vs $0.023).
FIX_RATIO = 0.25
REFINE_RATIO = 0.40
EDITOR_REFINE_RATIO = 1.0  # ADR-0006: editor mode costs substantially more than session
AUTO_REVIEW_RATIO = 0.35  # Auto-Resolve + consistency + MAS-LitEval audit (ADR-0023)
# Automatic mode's bounded redo pass prices as a share of a full translation: a guide, not a
# quote (ADR-0025), to be calibrated from recorded calls like the other ratios.
AUTO_REDO_RATIO = 0.2
AUTO_REVIEW_MAX_ROUNDS = 2  # Auto-Resolve rounds before the redo pass
AUTO_REDO_ROUNDS = 1  # redo passes over lines whose QA findings remain
FIX_REFINE_RATIO = FIX_RATIO + REFINE_RATIO
RANGE = (0.85, 1.3)

Progress = Callable[[float, str], None]


class PipelinePlan(BaseModel):
    """What the volume page shows before the one cost question."""

    volume_id: int
    mode: RunMode = "pipeline"
    model: str  # translate model, provider:model
    low_usd: float | None  # None: a model without a known price (subscription or unpriced)
    high_usd: float | None
    low_minutes: float
    high_minutes: float
    cap_usd: float | None  # the run stops before spending past it (config budget_usd)
    spent_usd: float  # already spent on this volume (counted against the cap)
    needs_prescan: bool
    unpriced: list[str]
    # Every model the run needs can start here (key present, binary installed); when not,
    # the page shows the way to Settings instead of a cost question for a run that cannot start.
    ready: bool
    not_ready: list[services.StageReadiness]
    local: bool = False  # every model it needs runs on this machine: no money at all
    # "Try the first chapter": reading ahead (when needed) plus that chapter's translation. It
    # may start when only the review model, which it does not use, is missing.
    sample_ready: bool = True
    sample_low_usd: float | None = None
    sample_high_usd: float | None = None
    # What each paid button costs on its own (middle of the range; None: no known price), so the
    # buttons can say it: prescan, translate, pronoun-fix, refine.
    step_usd: dict[str, float | None] = {}
    # The model each stage would call, by stage key: translate, prescan_map, prescan_reduce,
    # review, refine. The monitor names the current stage's model.
    stage_models: dict[str, str] = {}


class StepCost(BaseModel):
    step: str  # prescan | translate | pronoun-fix | refine | review | learn | redo | compare
    cost_usd: float


class PipelineResult(BaseModel):
    steps_done: list[Step]
    stopped_for_review: bool  # stopped after reading ahead so the reader checks characters
    written: int  # lines translated; the later steps rewrite some of them again
    failed: int


class AutoResult(BaseModel):
    """What :func:`run_auto` did; the review counters come from its one audit report."""

    steps_done: list[Step]
    written: int
    failed: int
    fixed: int = 0
    dismissed: int = 0
    escalated: int = 0
    rejected: int = 0
    redo_written: int = 0
    redo_rounds: int = 0
    open_issues: int = 0
    score: int | None = None
    verdict: str | None = None


def _needs_prescan(settings: Settings, volume_id: int) -> bool:
    """No Phase 1 yet, or chapters whose map failed: a rerun retries only those."""
    with open_db(settings.db_path) as conn:
        dry = settings.prescan_map.provider == repo.DRY_RUN_MODEL
        none = repo.prescan_done(conn, volume_id, dry_run=dry) is None
    return none or bool(services.prescan_map_failures(settings, volume_id))


def _stages(needs_prescan: bool) -> tuple[services.PaidStage, ...]:
    # Reading ahead's two models matter only while it still has work to do.
    return ("translate", *(services.PRESCAN_STAGES if needs_prescan else ()))


def paid_stages(settings: Settings, volume_id: int) -> tuple[services.PaidStage, ...]:
    """The models a run of this volume needs (pronoun fix and refine use the translate one)."""
    return _stages(_needs_prescan(settings, volume_id))


def plan(settings: Settings, volume_id: int, *, mode: RunMode = "pipeline") -> PipelinePlan:
    est = services.estimate(settings, volume_id)
    with open_db(settings.db_path) as conn:
        spent = repo.volume_cost(conn, volume_id).cost_usd
    needs_prescan = _needs_prescan(settings, volume_id)
    p1 = est.phase1_usd if needs_prescan else 0.0
    # Pronoun fix and refine read the whole volume, not only what is left to translate: price
    # them on every source token (an already refined scene is skipped, so this errs high).
    profile = settings.providers.get(settings.translate.provider)
    on_machine = is_local(settings, settings.translate)
    whole = (
        0.0
        if on_machine
        else phase2_cost(
            settings.translate.model,
            est.source_tokens,
            extra=profile.prices if profile is not None else None,
            vendor=vendor_of(profile),
            fetched=cached_prices_for(settings.price_cache_file, settings.translate.provider),
        )
    )
    review_choice = services.review_model(settings)
    review_local = is_local(settings, review_choice)
    review_profile = settings.providers.get(review_choice.provider)
    review_whole = (
        0.0
        if review_local
        else phase2_cost(
            review_choice.model,
            est.source_tokens,
            extra=review_profile.prices if review_profile is not None else None,
            vendor=vendor_of(review_profile),
            fetched=cached_prices_for(settings.price_cache_file, review_choice.provider),
        )
    )
    refine_cost = (
        None
        if whole is None
        else whole * REFINE_RATIO
        if settings.refine_mode == "session"
        else None
        if review_whole is None
        else review_whole * EDITOR_REFINE_RATIO
    )
    need_review = settings.auto_review or settings.refine_mode == "editor" or mode == "auto"
    auto_review_cost = (
        0.0
        if not need_review
        else None
        if review_whole is None
        else review_whole * AUTO_REVIEW_RATIO
    )
    redo_cost = (
        0.0
        if mode != "auto"
        else None
        if whole is None
        else whole * AUTO_REDO_RATIO * AUTO_REDO_ROUNDS
    )
    total = (
        None
        if (
            p1 is None
            or est.phase2_usd is None
            or whole is None
            or refine_cost is None
            or auto_review_cost is None
            or redo_cost is None
        )
        else p1 + est.phase2_usd + whole * FIX_RATIO + refine_cost + auto_review_cost + redo_cost
    )
    # Fix + refine take ~0.3 of a full translation's time (BENCHMARK: ~1 vs ~5.5 min/chapter).
    whole_minutes = (
        est.phase2_minutes * est.source_tokens / est.untranslated_tokens
        if est.untranslated_tokens
        else est.source_tokens / 1000 * SECONDS_PER_KTOK / max(1, settings.concurrency) / 60
    )
    minutes = (
        (est.phase1_minutes if needs_prescan else 0.0) + est.phase2_minutes + whole_minutes * 0.3
    )
    if mode == "auto":
        # The AI review and the bounded redo pass add wall time; same guide ratios as the cost.
        minutes += whole_minutes * (AUTO_REVIEW_RATIO + AUTO_REDO_RATIO * AUTO_REDO_ROUNDS)
    readiness = services.stage_readiness(settings, _stages(needs_prescan))
    sample_ready = all(r.status == "ready" for r in readiness)
    if need_review:
        readiness.extend(services.review_readiness(settings))
    not_ready = [r for r in readiness if r.status != "ready"]
    review_unpriced = mode == "auto" and review_whole is None and not review_local
    try:
        share = services.sample_chapter(settings, volume_id).share
    except ValueError:  # no text at all
        share = 0.0
    trial = None if p1 is None or whole is None else p1 + whole * share
    return PipelinePlan(
        volume_id=volume_id,
        mode=mode,
        model=str(settings.translate),
        low_usd=None if total is None else round(total * RANGE[0], 2),
        high_usd=None if total is None else round(total * RANGE[1], 2),
        low_minutes=round(minutes * RANGE[0], 1),
        high_minutes=round(minutes * RANGE[1], 1),
        cap_usd=settings.budget_usd,
        spent_usd=round(spent, 4),
        needs_prescan=needs_prescan,
        unpriced=sorted({*est.unpriced, *([str(review_choice)] if review_unpriced else [])}),
        local=on_machine
        and (
            not needs_prescan
            or all(is_local(settings, c) for c in (settings.prescan_map, settings.prescan_reduce))
        )
        and (not need_review or review_local),
        ready=not not_ready,
        not_ready=not_ready,
        sample_ready=sample_ready,
        sample_low_usd=None if trial is None else round(trial * RANGE[0], 2),
        sample_high_usd=None if trial is None else round(trial * RANGE[1], 2),
        step_usd={
            "prescan": _usd(est.phase1_usd),
            "translate": _usd(est.phase2_usd),
            "pronoun-fix": None if whole is None else _usd(whole * FIX_RATIO),
            "refine": None if refine_cost is None else _usd(refine_cost),
            "auto-review": None
            if review_whole is None
            else _usd(review_whole * (EDITOR_REFINE_RATIO + AUTO_REVIEW_RATIO)),
            "resolve-issues": None
            if review_whole is None
            else _usd(review_whole * AUTO_REVIEW_RATIO),
        },
        stage_models={
            "translate": str(settings.translate),
            "prescan_map": str(settings.prescan_map),
            "prescan_reduce": str(settings.prescan_reduce),
            "review": str(review_choice),
            "refine": str(
                settings.translate if settings.refine_mode == "session" else review_choice
            ),
        },
    )


class QueuePlan(BaseModel):
    """What the shelf asks before "Translate whole series".

    Pipeline mode reads ahead and translates every volume not done yet (no pronoun fix or
    refine); automatic mode prices the full automatic pipeline (ADR-0025).
    """

    series_id: int
    mode: RunMode = "pipeline"
    series_name: str
    volumes: list[int]  # volumes still to do, in queue order (empty: all translated)
    low_usd: float | None  # None: a model without a known price
    high_usd: float | None
    low_minutes: float
    high_minutes: float
    spent_usd: float  # what the whole series has cost so far (a series budget counts it)
    cap_usd: float | None  # the per-volume cap in force; None: the cap is off
    unpriced: list[str]
    ready: bool
    not_ready: list[services.StageReadiness]
    local: bool = False


def queue_stages(settings: Settings, volumes: list[int]) -> tuple[services.PaidStage, ...]:
    """The models a series queue over these volumes needs."""
    if not volumes:
        return ()
    return _stages(any(_needs_prescan(settings, v) for v in volumes))


def queue_plan(settings: Settings, series_id: int, *, mode: RunMode = "pipeline") -> QueuePlan:
    """Sum of the per-volume estimates of what the queue has left (404: unknown series)."""
    todo = services.queue_volumes(settings, series_id, mode=mode)
    with open_db(settings.db_path) as conn:
        series = repo.get_series(conn, series_id)
        spent = repo.series_cost(conn, series_id)
    stages = queue_stages(settings, [v.id for v in todo])
    readiness = services.stage_readiness(settings, stages)
    if mode == "auto" and todo:
        readiness.extend(services.review_readiness(settings))
    not_ready = [r for r in readiness if r.status != "ready"]
    choices = [settings.translate, settings.prescan_map, settings.prescan_reduce]
    if mode == "auto":
        plans = [plan(settings, v.id, mode="auto") for v in todo]
        priced = all(p.low_usd is not None and p.high_usd is not None for p in plans)
        low = sum(p.low_usd or 0.0 for p in plans) if priced else None
        high = sum(p.high_usd or 0.0 for p in plans) if priced else None
        return QueuePlan(
            series_id=series.id,
            mode=mode,
            series_name=series.name,
            volumes=[v.id for v in todo],
            low_usd=None if low is None else round(low, 2),
            high_usd=None if high is None else round(high, 2),
            low_minutes=round(sum(p.low_minutes for p in plans), 1),
            high_minutes=round(sum(p.high_minutes for p in plans), 1),
            spent_usd=round(spent, 4),
            cap_usd=settings.budget_usd,
            unpriced=sorted({m for p in plans for m in p.unpriced}),
            ready=not not_ready,
            not_ready=not_ready,
            local=all(p.local for p in plans),
        )
    ests = [services.estimate(settings, v.id) for v in todo]
    costs = [(e.phase1_usd, e.phase2_usd) for e in ests]
    priced = all(a is not None and b is not None for a, b in costs)
    total = sum((a or 0.0) + (b or 0.0) for a, b in costs) if priced else None
    minutes = sum(e.phase1_minutes + e.phase2_minutes for e in ests)
    return QueuePlan(
        series_id=series.id,
        mode=mode,
        series_name=series.name,
        volumes=[v.id for v in todo],
        low_usd=None if total is None else round(total * RANGE[0], 2),
        high_usd=None if total is None else round(total * RANGE[1], 2),
        low_minutes=round(minutes * RANGE[0], 1),
        high_minutes=round(minutes * RANGE[1], 1),
        spent_usd=round(spent, 4),
        cap_usd=settings.budget_usd,
        unpriced=sorted({m for e in ests for m in e.unpriced}),
        ready=not not_ready,
        not_ready=not_ready,
        local=all(is_local(settings, c) for c in choices),
    )


def _usd(value: float | None) -> float | None:
    return None if value is None else round(value, 4)


def step_of(purpose: str) -> str:
    """The step a model call belongs to (``volume.steps.<step>`` in the app), from its purpose."""
    if purpose.startswith(services.COMPARE_PURPOSE):
        return "compare"  # before the others: a comparison's calls are named compare.translate.*
    if purpose.startswith("prescan."):
        return "prescan"
    if purpose == "translate.pronoun_fix":
        return "pronoun-fix"
    if purpose in {"translate.refine", "translate.review"}:
        return "refine"
    if purpose == "translate.redo":
        return "redo"
    if purpose.startswith("review."):
        return "review"
    if purpose.startswith("reference."):
        return "learn"
    return "translate"


def step_costs(settings: Settings, volume_id: int) -> list[StepCost]:
    """What each step has cost this volume (the finished page's breakdown), from ``llm_call``."""
    with open_db(settings.db_path) as conn:
        by_purpose = repo.cost_by_purpose(conn, volume_id)
    out: dict[str, float] = {}
    for purpose, usd in by_purpose.items():
        step = step_of(purpose)
        out[step] = out.get(step, 0.0) + usd
    order = [*STEPS, "review", "learn", "redo", "compare"]
    return [StepCost(step=s, cost_usd=round(out[s], 4)) for s in order if s in out]


def run(
    settings: Settings,
    volume_id: int,
    *,
    review_characters: bool = False,
    chapter_ids: list[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> PipelineResult:
    """Run the steps in order; ``review_characters`` stops after reading ahead.

    ``chapter_ids`` is a trial run: read ahead over the whole volume as usual (names and address
    need it), translate only those chapters, then check them. Fixing pronouns and editing wait for
    the full run, which keeps the lines already translated.
    """
    if chapter_ids is not None and not chapter_ids:
        raise ValueError("lượt dịch thử cần ít nhất một chương")
    steps = SAMPLE_STEPS if chapter_ids else STEPS
    total = len(steps)
    done: list[Step] = []
    base = 0.0
    written = failed = 0
    scale = sum(_WEIGHT[s] for s in steps)  # a trial run's fewer steps still fill the bar

    def stepper(i: int, step: Step) -> Progress:
        def report(frac: float, detail: str) -> None:
            if progress is not None:
                share = _WEIGHT[step] / scale
                progress(min(1.0, base + share * frac), f"{i}/{total} {LABELS[step]}: {detail}")

        return report

    for i, step in enumerate(steps, start=1):
        if cancel is not None and cancel.is_set():
            # Not a silent "done": the job must show it stopped before the remaining steps.
            raise Cancelled
        report = stepper(i, step)
        report(0.0, "bắt đầu")
        if step == "prescan":
            if _needs_prescan(settings, volume_id):
                services.prescan(settings, volume_id, progress=report, cancel=cancel)
                if failed_maps := services.prescan_map_failures(settings, volume_id):
                    # A partial bible would translate names and pronouns wrong: stop and say so.
                    raise coded(
                        PipelineError(
                            f"đọc trước lỗi ở chương {failed_maps}; bấm dịch lại để thử lại"
                        ),
                        "prescan_failed",
                        chapters=str(failed_maps),
                    )
            # Pairs a cue or the editor doubted stop the run even unasked: a wrong pair costs a
            # retranslate of every scene the two share (ADR-0004).
            wait = review_characters or services.flagged_pairs(settings, volume_id) > 0
            if wait and not _approved(settings, volume_id):
                done.append(step)
                return PipelineResult(steps_done=done, stopped_for_review=True, written=0, failed=0)
            # The one confirmation covered this: proposed pairs stay proposed for the next
            # volume to refine, as the unattended queue does. A trial's question covered only
            # the trial: the reader still reviews (or the full run approves) the notebook.
            if not chapter_ids:
                services.approve_bible(settings, volume_id, confirm_edges=False)
        elif step == "translate":
            st = services.translate(
                settings, volume_id, chapter_ids=chapter_ids, progress=report, cancel=cancel
            )
            written += st.segments_written
            failed += st.segments_failed
            if failed:
                # Fixing and editing a half-translated volume pays early for scenes that will
                # be translated again; stop here like the queue does.
                done.append(step)
                return PipelineResult(
                    steps_done=done, stopped_for_review=False, written=written, failed=failed
                )
        elif step == "pronoun-fix":
            state = _pronoun_state(settings, volume_id)
            if state and state != _last_pronoun_state(settings, volume_id):
                services.fix_pronouns(settings, volume_id, progress=report, cancel=cancel)
                # What is still flagged after this fix was already asked once: a rerun of the
                # pipeline must not pay for the same lines again.
                _record_pronoun_state(settings, volume_id)
        elif step == "refine":
            services.refine(
                settings,
                volume_id,
                mode=settings.refine_mode,
                progress=report,
                cancel=cancel,
            )
        else:
            services.qa(settings, volume_id, chapter_ids=chapter_ids)
            if settings.auto_review and not chapter_ids:
                report(0.5, "tổng duyệt AI")
                services.auto_review(
                    settings,
                    volume_id,
                    run_editor=False,
                    resolve_issues=True,
                    check_consistency=True,
                    score_audit=True,
                    progress=report,
                    cancel=cancel,
                )
        report(1.0, "xong")
        base += _WEIGHT[step] / scale
        done.append(step)
    return PipelineResult(steps_done=done, stopped_for_review=False, written=written, failed=failed)


def run_auto(
    settings: Settings,
    volume_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> AutoResult:
    """One button, no stops: the same steps, the notebook approved, AI review with a redo pass.

    The review cycle is skipped when its audit is already current (``auto_cycle_current``), so a
    rerun after a stop does not pay for the audit again. Failed lines still stop after translate,
    and a partial notebook stops before translate, as in pipeline mode (ADR-0025).
    """
    total = len(STEPS)
    done: list[Step] = []
    base = 0.0
    written = failed = 0
    scale = sum(AUTO_WEIGHT[s] for s in STEPS)
    review: AuditReport | None = None
    qa_open: int | None = None

    def stepper(i: int, step: Step) -> Progress:
        def say(frac: float, detail: str) -> None:
            if progress is not None:
                share = AUTO_WEIGHT[step] / scale
                progress(min(1.0, base + share * frac), f"{i}/{total} {LABELS[step]}: {detail}")

        return say

    for i, step in enumerate(STEPS, start=1):
        if cancel is not None and cancel.is_set():
            raise Cancelled
        say = stepper(i, step)
        say(0.0, "bắt đầu")
        if step == "prescan":
            if _needs_prescan(settings, volume_id):
                services.prescan(settings, volume_id, progress=say, cancel=cancel)
                if failed_maps := services.prescan_map_failures(settings, volume_id):
                    # Translating with a partial notebook is never worth the retry (invariant).
                    raise coded(
                        PipelineError(
                            f"đọc trước lỗi ở chương {failed_maps}; bấm dịch lại để thử lại"
                        ),
                        "prescan_failed",
                        chapters=str(failed_maps),
                    )
            # Automatic mode approves the notebook itself; flagged pairs stay flagged (ADR-0025).
            services.approve_bible(settings, volume_id, confirm_edges=False)
        elif step == "translate":
            st = services.translate(settings, volume_id, progress=say, cancel=cancel)
            written += st.segments_written
            failed += st.segments_failed
            if failed:
                done.append(step)
                return AutoResult(steps_done=done, written=written, failed=failed)
        elif step == "pronoun-fix":
            state = _pronoun_state(settings, volume_id)
            if state and state != _last_pronoun_state(settings, volume_id):
                services.fix_pronouns(settings, volume_id, progress=say, cancel=cancel)
                _record_pronoun_state(settings, volume_id)
        elif step == "refine":
            services.refine(
                settings,
                volume_id,
                mode=settings.refine_mode,
                progress=say,
                cancel=cancel,
            )
        else:
            qa_open = len(services.qa(settings, volume_id))
            if not services.auto_cycle_current(settings, volume_id):
                say(0.05, "tổng duyệt AI")
                review = services.auto_review(
                    settings,
                    volume_id,
                    run_editor=False,
                    resolve_issues=True,
                    check_consistency=True,
                    score_audit=True,
                    max_rounds=AUTO_REVIEW_MAX_ROUNDS,
                    redo_rounds=AUTO_REDO_ROUNDS,
                    auto_cycle=True,
                    progress=say,
                    cancel=cancel,
                )
        say(1.0, "xong")
        base += AUTO_WEIGHT[step] / scale
        done.append(step)
    skipped_cycle = review is None
    if review is None:
        review = services.last_review_report(settings, volume_id).report
    # A skipped cycle reports the audit's counts, but the open count follows the QA it just ran
    # (a QA rule may have changed since that audit without rewriting any line).
    open_issues = (
        qa_open
        if skipped_cycle and qa_open is not None
        else review.open_issues
        if review is not None
        else 0
    )
    return AutoResult(
        steps_done=done,
        written=written,
        failed=failed,
        fixed=review.auto_fixed if review is not None else 0,
        dismissed=review.auto_dismissed if review is not None else 0,
        escalated=review.escalated if review is not None else 0,
        rejected=review.rejected if review is not None else 0,
        redo_written=review.redo_written if review is not None else 0,
        redo_rounds=review.redo_rounds if review is not None else 0,
        open_issues=open_issues,
        score=review.overall_score if review is not None else None,
        verdict=str(review.verdict) if review is not None else None,
    )


def run_auto_queue(
    settings: Settings,
    series_id: int,
    *,
    only: Collection[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
    on_step: Callable[[int, services.QueueStep], None] | None = None,
) -> services.QueueResult:
    """The automatic mode of "translate whole series" (ADR-0025): the full run per volume.

    The series budget caps every volume and every run, as in the pipeline queue. A volume that
    stopped on failed lines or an error stops the queue and is reported with its cause.
    """
    todo = services.queue_volumes(settings, series_id, mode="auto")
    if only is not None:
        todo = [v for v in todo if v.id in only]
    result = services.QueueResult()
    for vol in todo:
        try:
            run = services.within_series_budget(settings, series_id, vol.id, series_budget_usd)
            if on_step is not None:
                on_step(vol.id, "auto")
            done = run_auto(run, vol.id, progress=progress, cancel=cancel)
        except (LLMError, StoreError, PrescanCancelled, Cancelled) as exc:
            error = str(exc)
            if isinstance(exc, NotFoundError):
                error = f"không tìm thấy {error}"
            result.failed, result.error = vol.id, error
            result.cause = exc
            return result
        if done.failed:
            result.failed = vol.id
            result.segments_failed = done.failed
            result.error = f"{done.failed} đoạn bị lỗi; chạy lại hàng đợi để thử lại"
            return result
        result.translated.append(vol.id)
        result.open_issues += done.open_issues
    return result


_FIXED_EVENT = "pipeline.pronoun_fixed"


def _pronoun_state(settings: Settings, volume_id: int) -> str:
    """Digest of the open pronoun warnings and the text they are about ("" = none open)."""
    with open_db(settings.db_path) as conn:
        flagged = sorted(
            {
                i.segment_id
                for i in repo.list_qa_issues(conn, volume_id=volume_id)
                if i.code == "pronoun" and i.segment_id is not None
            }
        )
        trs = repo.get_translations(conn, flagged)
    if not flagged:
        return ""
    text = "\x1e".join(f"{sid}\x1f{trs[sid].text if sid in trs else ''}" for sid in flagged)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _last_pronoun_state(settings: Settings, volume_id: int) -> str:
    with open_db(settings.db_path) as conn:
        last = repo.latest_event(conn, volume_id=volume_id, kind=_FIXED_EVENT)
    return str((last or {}).get("state", ""))


def _record_pronoun_state(settings: Settings, volume_id: int) -> None:
    state = _pronoun_state(settings, volume_id)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.add_event(conn, volume_id=volume_id, kind=_FIXED_EVENT, payload={"state": state})


def _approved(settings: Settings, volume_id: int) -> bool:
    with open_db(settings.db_path) as conn:
        return repo.bible_approved(conn, volume_id)


# ------------------------------------------------------------------ blind model comparison
# Share of the bar for reading ahead when a comparison has to do it first (the rest is split
# between the two sides).
_COMPARE_PRESCAN_WEIGHT = 0.3


class ComparePlan(BaseModel):
    """The cost question of a two-model comparison (ADR-0020): reading ahead when the notebook
    is new, then the sample chapter once per model, about twice one trial chapter."""

    volume_id: int
    chapter: str  # the sample chapter both models translate
    needs_prescan: bool
    low_usd: float | None  # None: a model without a known price (subscription or unpriced)
    high_usd: float | None
    # One trial chapter with the volume's own translate model, so the question can say "about
    # twice a trial".
    sample_low_usd: float | None
    sample_high_usd: float | None
    cap_usd: float | None
    spent_usd: float
    local: bool  # both models (and reading ahead, when needed) run on this machine
    unpriced: list[str]
    ready: bool
    not_ready: list[services.StageReadiness]


def _chapter_cost(settings: Settings, choice: ModelChoice, tokens: float) -> float | None:
    """Phase 2 price of ``tokens`` source tokens with one model (0 on this machine)."""
    if is_local(settings, choice):
        return 0.0
    profile = settings.providers.get(choice.provider)
    return phase2_cost(
        choice.model,
        round(tokens),
        extra=profile.prices if profile is not None else None,
        vendor=vendor_of(profile),
        fetched=cached_prices_for(settings.price_cache_file, choice.provider),
    )


def _is_plan(settings: Settings, choice: ModelChoice) -> bool:
    profile = settings.providers.get(choice.provider)
    return profile is not None and profile.kind in PLAN_KINDS


def compare_plan(settings: Settings, volume_id: int, spec_a: str, spec_b: str) -> ComparePlan:
    """What :func:`compare` will cost, from the same estimate as the volume plan."""
    choices = services.compare_routes(spec_a, spec_b)
    est = services.estimate(settings, volume_id)
    sample = services.sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        spent = repo.volume_cost(conn, volume_id).cost_usd
    needs_prescan = _needs_prescan(settings, volume_id)
    p1 = est.phase1_usd if needs_prescan else 0.0
    tokens = est.source_tokens * sample.share
    sides = [_chapter_cost(settings, c, tokens) for c in choices]
    own = _chapter_cost(settings, settings.translate, tokens)
    total = None if p1 is None or None in sides else p1 + sum(c or 0.0 for c in sides)
    trial = None if p1 is None or own is None else p1 + own
    readiness = services.compare_readiness(settings, choices)
    if needs_prescan:
        readiness += services.stage_readiness(settings, services.PRESCAN_STAGES)
    # Exclude subscription providers (quota, not money) and settings.translate (never called).
    stages = [
        *((settings.prescan_map, settings.prescan_reduce) if needs_prescan else ()),
        *choices,
    ]
    unpriced = sorted(
        {
            str(c)
            for c in stages
            if not _is_plan(settings, c)
            and not is_local(settings, c)
            and _chapter_cost(settings, c, max(1.0, tokens)) is None
        }
    )
    return ComparePlan(
        volume_id=volume_id,
        chapter=sample.title,
        needs_prescan=needs_prescan,
        low_usd=None if total is None else round(total * RANGE[0], 2),
        high_usd=None if total is None else round(total * RANGE[1], 2),
        sample_low_usd=None if trial is None else round(trial * RANGE[0], 2),
        sample_high_usd=None if trial is None else round(trial * RANGE[1], 2),
        cap_usd=settings.budget_usd,
        spent_usd=round(spent, 4),
        local=all(is_local(settings, c) for c in choices)
        and (
            not needs_prescan
            or all(is_local(settings, c) for c in (settings.prescan_map, settings.prescan_reduce))
        ),
        unpriced=unpriced,
        ready=all(r.status == "ready" for r in readiness),
        not_ready=[r for r in readiness if r.status != "ready"],
    )


def compare_stages(settings: Settings, volume_id: int) -> tuple[services.PaidStage, ...]:
    """Configured steps a comparison also needs: reading ahead, while the notebook is new."""
    return services.PRESCAN_STAGES if _needs_prescan(settings, volume_id) else ()


def compare(
    settings: Settings,
    volume_id: int,
    spec_a: str,
    spec_b: str,
    *,
    budget_usd: float | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> services.CompareRun:
    """Read ahead when needed (both models need the notebook), then compare the two models on
    the sample chapter. ``budget_usd`` caps this run on top of the volume's own cap.

    Progress reads ``"<n>/3 <step>: <detail>"`` like :func:`run`, the two translations as
    "Lượt 1"/"Lượt 2", never A or B. A flagged address pair does not stop it: both sides get
    the same notebook, and the reader still reviews it later.
    """
    services.compare_routes(spec_a, spec_b)  # a bad pair fails before anything is paid
    if budget_usd is not None:
        with open_db(settings.db_path) as conn:
            spent = repo.volume_cost(conn, volume_id).cost_usd
        cap = spent + max(0.0, budget_usd)
        if settings.budget_usd is not None:
            cap = min(cap, settings.budget_usd)
        settings = settings.model_copy(update={"budget_usd": cap})
    prescan_share = _COMPARE_PRESCAN_WEIGHT if _needs_prescan(settings, volume_id) else 0.0
    side_share = (1.0 - prescan_share) / 2

    def reporter(step: int, label: str, base: float, share: float) -> Progress:
        def report(frac: float, detail: str) -> None:
            if progress is not None:
                progress(min(1.0, base + share * frac), f"{step}/3 {label}: {detail}")

        return report

    report = reporter(1, LABELS["prescan"], 0.0, prescan_share)
    report(0.0, "bắt đầu")
    if prescan_share:
        services.prescan(settings, volume_id, progress=report, cancel=cancel)
        if failed := services.prescan_map_failures(settings, volume_id):
            raise coded(
                PipelineError(f"đọc trước lỗi ở chương {failed}; bấm so sánh lại để thử lại"),
                "prescan_failed",
                chapters=str(failed),
            )
    report(1.0, "xong")

    def side(n: int) -> Progress:
        # "Lượt 1", not "Bản A": the two sides run in a random order of their own.
        return reporter(2 + n, f"Lượt {n + 1}", prescan_share + side_share * n, side_share)

    return services.compare_models(
        settings, volume_id, spec_a, spec_b, progress=side, cancel=cancel
    )
