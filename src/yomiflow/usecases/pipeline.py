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
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from yomiflow.engines.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.engines.translate.reviewer import AuditReport
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import LLMError
from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.profiles import vendor_of
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.estimate import (
    SECONDS_PER_KTOK,
    Estimate,
    costs_no_money,
    is_local,
    money_left,
    on_quota,
    phase1_cost,
    phase2_cost,
    read_cost,
    uses_quota,
    without_price,
)
from yomiflow.usecases.library.export import ExportReport


class PipelineError(StoreError):
    """The run stopped on purpose (a partial bible); the message says what to do."""


Step = Literal["prescan", "translate", "pronoun-fix", "refine", "qa", "export"]
RunMode = Literal["pipeline", "auto"]
STEPS: tuple[Step, ...] = ("prescan", "translate", "pronoun-fix", "refine", "qa")
AUTO_STEPS: tuple[Step, ...] = (*STEPS, "export")  # automatic mode ends with the book itself
SAMPLE_STEPS: tuple[Step, ...] = ("prescan", "translate", "qa")  # a trial chapter (run())
LABELS: dict[Step, str] = {
    "prescan": "Đọc trước",
    "translate": "Dịch",
    "pronoun-fix": "Soát xưng hô",
    "refine": "Biên tập lại",
    "qa": "Soát lỗi",
    "export": "Xuất EPUB",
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
    "qa": 0.22,
    "export": 0.01,
}
# fix-pronouns + refine session cost ≈ 0.65 times the translation itself (BENCHMARK: $0.033 vs
# $0.051 on benchmark ch.1, $0.023 vs $0.036 on ch.3); the range covers book-to-book spread.
# Of the 0.65: refine reads and rewrites more than the pronoun fix (BENCHMARK $0.036 vs $0.023).
# Since rev-v5 the drafts are new input instead of cached replay: about 0.15 more on such an API.
FIX_RATIO = 0.25
REFINE_RATIO = 0.55
EDITOR_REFINE_RATIO = 1.0  # ADR-0006: editor mode costs substantially more than session
AUTO_REVIEW_RATIO = 0.35  # Auto-Resolve + consistency + MAS-LitEval audit (ADR-0023)
# Reading a whole volume took two thirds of the time of its translation, call for call (helium).
READ_TIME_RATIO = 0.65
# Automatic mode's bounded redo pass prices as a share of a full translation: a guide, not a
# quote (ADR-0025), to be calibrated from recorded calls like the other ratios.
AUTO_REDO_RATIO = 0.2
AUTO_REVIEW_MAX_ROUNDS = 2  # Auto-Resolve rounds before the redo pass
AUTO_REDO_ROUNDS = 1  # redo passes over lines whose QA findings remain
FIX_REFINE_RATIO = FIX_RATIO + REFINE_RATIO
RANGE = (0.85, 1.3)

Progress = Callable[[float, str], None]


class PipelinePlan(BaseModel):
    """What the volume page shows before the one cost question.

    Amounts are not rounded, here and in QueuePlan: whoever shows them rounds. Ten books of a
    third of a cent, each rounded first, made a series that costs nothing.
    """

    volume_id: int
    mode: RunMode = "pipeline"
    model: str  # translate model, provider:model
    low_usd: float | None  # None: a model without a known price; a subscription (quota) adds 0
    high_usd: float | None
    low_minutes: float
    high_minutes: float
    cap_usd: float | None  # the run stops before spending past it (config budget_usd)
    spent_usd: float  # already spent on this volume (counted against the cap)
    needs_prescan: bool
    unpriced: list[str]  # cost money nobody can say beforehand; the cap counts what is reported
    # Every model the run needs can start here (key present, binary installed); when not,
    # the page shows the way to Settings instead of a cost question for a run that cannot start.
    ready: bool
    not_ready: list[services.StageReadiness]
    # Every model it needs, or may turn to, runs on this machine: no money, and no text leaves it.
    local: bool = False
    # Models elsewhere that get lines only when the translate model refuses or fails on them
    # (chain, refusal fallback, review model). They are not in the estimate.
    spares: list[str] = []
    # The same for a trial or the translate step alone. The whole run may use the review model
    # anyway, so it is no spare there; here nothing else calls it.
    translate_spares: list[str] = []
    # Models on a subscription: they use up its quota, which the cap cannot count or stop.
    quota: list[str] = []
    sample_quota: list[str] = []  # the same for a trial, which never reviews
    # "Try the first chapter": reading ahead (when needed) plus that chapter's translation. It
    # may start when only the review model, which it does not use, is missing.
    export_only: bool = False  # automatic mode has only the EPUB left to write: no model runs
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
    calls: int = 0
    failed: int = 0  # calls that ended in an error, retries that later worked aside
    input_tokens: int = 0
    cache_hit_tokens: int = 0  # part of input_tokens
    output_tokens: int = 0
    seconds: float = 0.0  # spent waiting for models; more than the clock when calls overlap


class PipelineResult(BaseModel):
    steps_done: list[Step]
    stopped_for_review: bool  # stopped after reading ahead so the reader checks characters
    written: int  # lines translated; the later steps rewrite some of them again
    failed: int  # lines no model could translate; the export keeps the original there
    stopped_on_errors: bool = False  # too many of them: the later steps did not run


class AutoResult(BaseModel):
    """What :func:`run_auto` did; the review counters come from its one audit report."""

    steps_done: list[Step]
    written: int
    failed: int  # as in PipelineResult
    stopped_on_errors: bool = False
    file: str = ""  # name of the exported EPUB
    left: int = 0  # lines that book keeps in the original, ``failed`` included
    warnings: int = 0  # what the check of the written file found
    to_check: bool = False  # the book lacks something that ``failed`` does not tell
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


def _money_left(
    settings: Settings, volume_id: int, est: Estimate
) -> tuple[float | None, float | None]:
    """:func:`money_left`, with the chapters a finished reading ahead still has to retry."""
    p1, p2 = money_left(settings, est)
    if est.phase1_done and (failed := len(services.prescan_map_failures(settings, volume_id))):
        with open_db(settings.db_path) as conn:
            chapters = len(repo.list_chapters(conn, volume_id))
        again = round(est.source_tokens * min(1.0, failed / max(1, chapters)))
        p1 = phase1_cost(settings, again, plan_usd=0.0)
    return p1, p2


def _stages(needs_prescan: bool) -> tuple[services.PaidStage, ...]:
    # Reading ahead's two models matter only while it still has work to do.
    return ("translate", *(services.PRESCAN_STAGES if needs_prescan else ()))


def paid_stages(settings: Settings, volume_id: int) -> tuple[services.PaidStage, ...]:
    """The models a run of this volume needs (pronoun fix and refine use the translate one)."""
    return _stages(_needs_prescan(settings, volume_id))


def _spares(settings: Settings, planned: Iterable[ModelChoice]) -> list[str]:
    """The models elsewhere that a run may turn to, beyond the ``planned`` ones."""
    known = set(planned)
    spares = services.spare_models(settings)
    return [str(c) for c in spares if c not in known and not is_local(settings, c)]


def plan(
    settings: Settings,
    volume_id: int,
    *,
    mode: RunMode = "pipeline",
    start_over: services.StartOver | None = None,
) -> PipelinePlan:
    est = services.estimate(settings, volume_id, start_over=start_over)
    with open_db(settings.db_path) as conn:
        spent = repo.volume_cost(conn, volume_id).cost_usd
    needs_prescan = start_over == "reread" or _needs_prescan(settings, volume_id)
    phase1_usd, phase2_usd = _money_left(settings, volume_id, est)
    p1 = phase1_usd if needs_prescan else 0.0
    # Pronoun fix and refine read the whole volume, not only what is left to translate: price
    # them on every source token (an already refined scene is skipped, so this errs high).
    profile = settings.providers.get(settings.translate.provider)
    whole = (
        0.0
        if costs_no_money(settings, settings.translate)
        else phase2_cost(
            settings.translate.model,
            est.source_tokens,
            extra=profile.prices if profile is not None else None,
            vendor=vendor_of(profile),
            fetched=cached_prices_for(settings.price_cache_file, settings.translate.provider),
        )
    )
    review_choice = services.review_model(settings)
    review_profile = settings.providers.get(review_choice.provider)
    review_whole = (
        0.0
        if costs_no_money(settings, review_choice)
        else phase2_cost(
            review_choice.model,
            est.source_tokens,
            extra=review_profile.prices if review_profile is not None else None,
            vendor=vendor_of(review_profile),
            fetched=cached_prices_for(settings.price_cache_file, review_choice.provider),
        )
    )
    # Reading every line replaces the audit of a sample, whose small share stays in the ratio.
    whole_read = settings.review_depth == "whole"
    read_usd = read_cost(settings, review_choice, est.source_tokens) if whole_read else 0.0
    known = review_whole is not None and read_usd is not None
    checking = (review_whole or 0.0) * AUTO_REVIEW_RATIO + (read_usd or 0.0) if known else None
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
    # With an editor and no AI review the run uses the review model, but only to edit.
    reviews = settings.auto_review or mode == "auto"
    auto_review_cost = checking if reviews else 0.0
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
            or phase2_usd is None
            or whole is None
            or refine_cost is None
            or auto_review_cost is None
            or redo_cost is None
        )
        else p1 + phase2_usd + whole * FIX_RATIO + refine_cost + auto_review_cost + redo_cost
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
    minutes += whole_minutes * READ_TIME_RATIO if reviews and whole_read else 0.0
    book_only = (
        mode == "auto" and start_over is None and services.only_export_left(settings, volume_id)
    )
    if book_only:  # no model is called
        total = minutes = 0.0
    readiness = services.stage_readiness(settings, _stages(needs_prescan))
    sample_ready = all(r.status == "ready" for r in readiness)
    if need_review:
        readiness.extend(services.review_readiness(settings))
    if book_only:
        readiness = []
    not_ready = [r for r in readiness if r.status != "ready"]
    trial_models = [
        settings.translate,
        *((settings.prescan_map, settings.prescan_reduce) if needs_prescan else ()),
    ]
    planned = [*trial_models, *((review_choice,) if need_review else ())]
    spares = [] if book_only else _spares(settings, planned)
    try:
        share = services.sample_chapter(settings, volume_id).share
    except ValueError:  # no text at all
        share = 0.0
    trial = None if p1 is None or whole is None else p1 + whole * share
    return PipelinePlan(
        volume_id=volume_id,
        mode=mode,
        model=str(settings.translate),
        low_usd=None if total is None else total * RANGE[0],
        high_usd=None if total is None else total * RANGE[1],
        low_minutes=minutes * RANGE[0],
        high_minutes=minutes * RANGE[1],
        cap_usd=settings.budget_usd,
        spent_usd=spent,
        needs_prescan=needs_prescan,
        unpriced=[] if book_only else without_price(settings, planned),
        local=not spares and all(is_local(settings, c) for c in planned),
        spares=spares,
        translate_spares=_spares(settings, [settings.translate]),
        quota=[] if book_only else on_quota(settings, planned),
        sample_quota=on_quota(settings, trial_models),
        ready=not not_ready,
        not_ready=not_ready,
        export_only=book_only,
        sample_ready=sample_ready,
        sample_low_usd=None if trial is None else trial * RANGE[0],
        sample_high_usd=None if trial is None else trial * RANGE[1],
        step_usd={
            "prescan": est.phase1_usd,
            "translate": est.phase2_usd,
            "pronoun-fix": None if whole is None else whole * FIX_RATIO,
            "refine": refine_cost,
            "auto-review": None
            if review_whole is None or checking is None or uses_quota(settings, review_choice)
            else review_whole * EDITOR_REFINE_RATIO + checking,
            "resolve-issues": None
            if review_whole is None or uses_quota(settings, review_choice)
            else review_whole * AUTO_REVIEW_RATIO,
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
    local: bool = False  # as in PipelinePlan
    spares: list[str] = []
    quota: list[str] = []
    export_only: int = 0  # how many of the volumes only wait for their EPUB (automatic mode)


def without_models(settings: Settings, volumes: Iterable[int], *, mode: RunMode) -> set[int]:
    """The volumes of a series queue that only wait for their EPUB."""
    if mode != "auto":
        return set()
    return {v for v in volumes if services.only_export_left(settings, v)}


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
    book_only = without_models(settings, [v.id for v in todo], mode=mode)
    paid = [v.id for v in todo if v.id not in book_only]
    stages = queue_stages(settings, paid)
    readiness = services.stage_readiness(settings, stages)
    if mode == "auto" and paid:
        readiness.extend(services.review_readiness(settings))
    not_ready = [r for r in readiness if r.status != "ready"]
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
            low_usd=low,
            high_usd=high,
            low_minutes=sum(p.low_minutes for p in plans),
            high_minutes=sum(p.high_minutes for p in plans),
            spent_usd=spent,
            cap_usd=settings.budget_usd,
            unpriced=sorted({m for p in plans for m in p.unpriced}),
            ready=not not_ready,
            not_ready=not_ready,
            export_only=len(book_only),
            local=all(p.local for p in plans),
            spares=sorted({m for p in plans for m in p.spares}),
            quota=sorted({m for p in plans for m in p.quota}),
        )
    ests = [services.estimate(settings, v.id) for v in todo]
    costs = [_money_left(settings, e.volume_id, e) for e in ests]
    priced = all(a is not None and b is not None for a, b in costs)
    total = sum((a or 0.0) + (b or 0.0) for a, b in costs) if priced else None
    minutes = sum(e.phase1_minutes + e.phase2_minutes for e in ests)
    choices = [settings.translate]
    if set(services.PRESCAN_STAGES) & set(stages):
        choices += [settings.prescan_map, settings.prescan_reduce]
    spares = _spares(settings, choices)
    return QueuePlan(
        series_id=series.id,
        mode=mode,
        series_name=series.name,
        volumes=[v.id for v in todo],
        low_usd=None if total is None else total * RANGE[0],
        high_usd=None if total is None else total * RANGE[1],
        low_minutes=minutes * RANGE[0],
        high_minutes=minutes * RANGE[1],
        spent_usd=spent,
        cap_usd=settings.budget_usd,
        unpriced=without_price(settings, choices) if todo else [],
        ready=not not_ready,
        not_ready=not_ready,
        local=not spares and all(is_local(settings, c) for c in choices),
        spares=spares,
        quota=on_quota(settings, choices) if todo else [],
    )


def step_costs(settings: Settings, volume_id: int) -> list[StepCost]:
    """What each step has used on this volume (the monitor's breakdown), from ``llm_call``."""
    with open_db(settings.db_path) as conn:
        by_purpose = repo.totals_by_purpose(conn, volume_id)
    out: dict[str, StepCost] = {}
    for t in by_purpose:
        step = services.step_of(t.purpose)
        row = out.setdefault(step, StepCost(step=step, cost_usd=0.0))
        row.cost_usd = round(row.cost_usd + t.cost_usd, 6)
        row.calls += t.calls
        row.failed += t.failed
        row.input_tokens += t.input_tokens
        row.cache_hit_tokens += t.cache_hit_tokens
        row.output_tokens += t.output_tokens
        row.seconds = round(row.seconds + t.latency_ms / 1000, 1)
    order = [*STEPS, "review", "learn", "redo", "compare"]
    return [out[s] for s in order if s in out]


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
            if chapter_ids and failed:
                done.append(step)  # a trial shows what this model does: nothing more to run
                return PipelineResult(
                    steps_done=done, stopped_for_review=False, written=written, failed=failed
                )
            if services.too_many_failed(settings, volume_id, failed):
                # Fixing and editing a half-translated volume pays early for scenes that will
                # be translated again; stop here like the queue does. A few lines do not stop it.
                done.append(step)
                return PipelineResult(
                    steps_done=done,
                    stopped_for_review=False,
                    written=written,
                    failed=failed,
                    stopped_on_errors=True,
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
    export_only: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> AutoResult:
    """One button, no stops: the same steps, the notebook approved, AI review with a redo pass.

    The review cycle is skipped when its audit is already current (``auto_cycle_current``), so a
    rerun after a stop does not pay for the audit again. Too many failed lines stop after
    translate, and a partial notebook stops before it, as in pipeline mode; a few lines stay in the
    original and are listed. The run ends with the EPUB in the library's folder (ADR-0025); when
    that is all an earlier run left to do, it is all this one does.

    ``export_only``: that is what the reader was told, so no key, price or budget was asked about.
    When a line has changed since, the run stops instead of paying.
    """
    if export_only and not services.models_done(settings, volume_id):
        raise services.export_only_changed()
    book_only = export_only or services.only_export_left(settings, volume_id)
    steps: tuple[Step, ...] = ("qa", "export") if book_only else AUTO_STEPS
    total = len(steps)
    done: list[Step] = []
    base = 0.0
    written = failed = 0
    if book_only:
        with open_db(settings.db_path) as conn:
            failed = len(repo.last_failures(conn, volume_id))
    book: ExportReport | None = None
    scale = sum(AUTO_WEIGHT[s] for s in steps)
    review: AuditReport | None = None
    qa_open: int | None = None

    def stepper(i: int, step: Step) -> Progress:
        def say(frac: float, detail: str) -> None:
            if progress is not None:
                share = AUTO_WEIGHT[step] / scale
                progress(min(1.0, base + share * frac), f"{i}/{total} {LABELS[step]}: {detail}")

        return say

    for i, step in enumerate(steps, start=1):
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
            if services.too_many_failed(settings, volume_id, failed):
                done.append(step)
                return AutoResult(
                    steps_done=done, written=written, failed=failed, stopped_on_errors=True
                )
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
        elif step == "export":
            book = _export(settings, volume_id)
        else:
            qa_open = len(services.qa(settings, volume_id))
            # A line edited since this run began does not turn writing the book into a paid review.
            if not book_only and not services.auto_cycle_current(settings, volume_id):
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
    unseen = review.unseen if review is not None else 0
    open_issues = unseen + (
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
        file=Path(book.output).name if book is not None else "",
        left=book.left_in_original if book is not None else 0,
        warnings=book.new_warnings if book is not None else 0,
        to_check=book is not None and _needs_a_look(book, failed),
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


def _needs_a_look(book: ExportReport, failed: int) -> bool:
    apart = book.mismatched or book.failed or book.new_warnings
    return bool(apart or (book.left_in_original and not failed))


def _export(settings: Settings, volume_id: int) -> ExportReport:
    """Write the volume's EPUB into the library's folder."""
    try:
        return services.export(settings, volume_id)
    except OSError as exc:
        path, reason = str(exc.filename or settings.out_dir), str(exc.strerror or exc)
        if isinstance(exc, PermissionError):  # the last export is open in a reader (Windows)
            raise coded(
                PipelineError(
                    f"đã dịch xong nhưng không ghi được {path} ({reason}); đóng file nếu đang "
                    "mở rồi xuất lại"
                ),
                "auto_export_locked",
                path=path,
                reason=reason,
            ) from exc
        raise coded(
            PipelineError(f"đã dịch xong nhưng chưa xuất được EPUB: {path} ({reason})"),
            "auto_export_failed",
            path=path,
            reason=reason,
        ) from exc


def run_auto_queue(
    settings: Settings,
    series_id: int,
    *,
    only: Collection[int] | None = None,
    export_only: Collection[int] = (),
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
    on_step: Callable[[int, services.QueueStep], None] | None = None,
) -> services.QueueResult:
    """The automatic mode of "translate whole series" (ADR-0025): the full run per volume.

    The series budget caps every volume and every run, as in the pipeline queue. A volume that
    stopped on failed lines or an error stops the queue and is reported with its cause.
    ``export_only``: volumes the reader was told would only get their EPUB (:func:`run_auto`).
    """
    todo = services.queue_volumes(settings, series_id, mode="auto")
    if only is not None:
        todo = [v for v in todo if v.id in only]
    result = services.QueueResult()
    for vol in todo:
        if services.queue_finished(settings, vol.id, mode="auto"):
            continue
        # Writing the book costs nothing: a budget that is used up does not stop it.
        book_only = vol.id in export_only or services.only_export_left(settings, vol.id)
        try:
            run = (
                settings
                if book_only
                else services.within_series_budget(settings, series_id, vol.id, series_budget_usd)
            )
            if on_step is not None:
                on_step(vol.id, "auto")
            done = run_auto(run, vol.id, export_only=book_only, progress=progress, cancel=cancel)
        except (LLMError, StoreError, PrescanCancelled, Cancelled) as exc:
            error = str(exc)
            if isinstance(exc, NotFoundError):
                error = f"không tìm thấy {error}"
            result.failed, result.error = vol.id, error
            result.cause = exc
            return result
        if done.stopped_on_errors:
            result.failed = vol.id
            result.segments_failed = done.failed
            result.error = f"{done.failed} đoạn bị lỗi; chạy lại hàng đợi để thử lại"
            return result
        result.translated.append(vol.id)
        result.open_issues += done.open_issues
        result.missing += done.failed
        if done.to_check:
            result.to_check.append(vol.id)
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
