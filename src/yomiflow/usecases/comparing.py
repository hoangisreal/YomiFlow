"""Two models on one sample chapter, judged blind (ADR-0020): its cost question and its run.

Reading ahead, when the notebook is new, is the pipeline's own first step; the two translations
are ``services.compare_models``.
"""

from __future__ import annotations

import threading

from pydantic import BaseModel

from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.profiles import PLAN_KINDS, vendor_of
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import coded
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.estimate import is_local, phase2_cost
from yomiflow.usecases.pipeline import LABELS, RANGE, PipelineError, Progress, _needs_prescan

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

    Progress reads ``"<n>/3 <step>: <detail>"`` like :func:`pipeline.run`, the two translations
    as "Lượt 1"/"Lượt 2", never A or B. A flagged address pair does not stop it: both sides get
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
