"""Models side by side on one sample chapter, judged blind (ADR-0020): cost question and run.

Reading ahead, when the notebook is new, is the pipeline's own first step; the translations
are ``services.compare_models``.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

from pydantic import BaseModel

from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.profiles import vendor_of
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import coded
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.estimate import (
    costs_no_money,
    is_local,
    on_quota,
    phase2_cost,
    uses_quota,
    without_price,
)
from yomiflow.usecases.pipeline import LABELS, PipelineError, Progress
from yomiflow.usecases.planning import RANGE, _money_left, _needs_prescan

# Share of the bar for reading ahead when a comparison has to do it first (the rest is split
# between the sides).
_COMPARE_PRESCAN_WEIGHT = 0.3


class ComparePlan(BaseModel):
    """The cost question of a comparison (ADR-0020): reading ahead when the notebook is new, then
    the sample chapter once per model."""

    volume_id: int
    chapter: str  # the sample chapter every model translates
    needs_prescan: bool
    low_usd: float | None  # None: a model without a known price; a subscription (quota) adds 0
    high_usd: float | None
    # One trial chapter with the volume's own translate model, to compare the price with.
    sample_low_usd: float | None
    sample_high_usd: float | None
    cap_usd: float | None
    spent_usd: float
    local: bool  # every model (and reading ahead, when needed) runs on this machine
    unpriced: list[str]
    quota: list[str]  # models on a subscription, which no cap counts or stops
    ready: bool
    not_ready: list[services.StageReadiness]


def _chapter_cost(settings: Settings, choice: ModelChoice, tokens: float) -> float | None:
    """Phase 2 price of ``tokens`` source tokens with one model (0: none of it is money)."""
    if costs_no_money(settings, choice):
        return 0.0
    profile = settings.providers.get(choice.provider)
    return phase2_cost(
        choice.model,
        round(tokens),
        extra=profile.prices if profile is not None else None,
        vendor=vendor_of(profile),
        fetched=cached_prices_for(settings.price_cache_file, choice.provider),
    )


def compare_plan(
    settings: Settings,
    volume_id: int,
    specs: Sequence[str],
    efforts: Sequence[Thinking | None] = (),
) -> ComparePlan:
    """What :func:`compare` will cost, from the same estimate as the volume plan."""
    choices = [route.choice for route in services.compare_routes(specs, efforts)]
    est = services.estimate(settings, volume_id)
    sample = services.sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        spent = repo.volume_cost(conn, volume_id).cost_usd
    needs_prescan = _needs_prescan(settings, volume_id)
    p1 = _money_left(settings, volume_id, est)[0] if needs_prescan else 0.0
    tokens = est.source_tokens * sample.share
    sides = [_chapter_cost(settings, c, tokens) for c in choices]
    own = _chapter_cost(settings, settings.translate, tokens)
    total = None if p1 is None or None in sides else p1 + sum(c or 0.0 for c in sides)
    no_trial = p1 is None or own is None or uses_quota(settings, settings.translate)
    trial = None if no_trial else (p1 or 0.0) + (own or 0.0)
    readiness = services.compare_readiness(settings, choices)
    if needs_prescan:
        readiness += services.stage_readiness(settings, services.PRESCAN_STAGES)
    # Not settings.translate: a comparison never calls it for itself.
    stages = [
        *((settings.prescan_map, settings.prescan_reduce) if needs_prescan else ()),
        *choices,
    ]
    return ComparePlan(
        volume_id=volume_id,
        chapter=sample.title,
        needs_prescan=needs_prescan,
        low_usd=None if total is None else total * RANGE[0],
        high_usd=None if total is None else total * RANGE[1],
        sample_low_usd=None if trial is None else trial * RANGE[0],
        sample_high_usd=None if trial is None else trial * RANGE[1],
        cap_usd=settings.budget_usd,
        spent_usd=spent,
        local=all(is_local(settings, c) for c in choices)
        and (
            not needs_prescan
            or all(is_local(settings, c) for c in (settings.prescan_map, settings.prescan_reduce))
        ),
        unpriced=without_price(settings, stages),
        quota=on_quota(settings, stages),
        ready=all(r.status == "ready" for r in readiness),
        not_ready=[r for r in readiness if r.status != "ready"],
    )


def compare_stages(settings: Settings, volume_id: int) -> tuple[services.PaidStage, ...]:
    """Configured steps a comparison also needs: reading ahead, while the notebook is new."""
    return services.PRESCAN_STAGES if _needs_prescan(settings, volume_id) else ()


def compare(
    settings: Settings,
    volume_id: int,
    specs: Sequence[str],
    *,
    efforts: Sequence[Thinking | None] = (),
    budget_usd: float | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> services.CompareRun:
    """Read ahead when needed (every model needs the notebook), then compare the models on the
    sample chapter. ``budget_usd`` caps this run on top of the volume's own cap.

    Progress reads ``"<n>/<total> <step>: <detail>"`` like :func:`pipeline.run`, the translations
    as "Lượt 1", "Lượt 2"…, never A or B. A flagged address pair does not stop it: every side gets
    the same notebook, and the reader still reviews it later.
    """
    count = len(services.compare_routes(specs, efforts))  # a bad list fails before anything is paid
    if budget_usd is not None:
        with open_db(settings.db_path) as conn:
            spent = repo.volume_cost(conn, volume_id).cost_usd
        cap = spent + max(0.0, budget_usd)
        if settings.budget_usd is not None:
            cap = min(cap, settings.budget_usd)
        settings = settings.model_copy(update={"budget_usd": cap})
    prescan_share = _COMPARE_PRESCAN_WEIGHT if _needs_prescan(settings, volume_id) else 0.0
    side_share = (1.0 - prescan_share) / count

    def reporter(step: int, label: str, base: float, share: float) -> Progress:
        def report(frac: float, detail: str) -> None:
            if progress is not None:
                progress(min(1.0, base + share * frac), f"{step}/{count + 1} {label}: {detail}")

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
        # "Lượt 1", not "Bản A": the sides run in a random order of their own.
        return reporter(2 + n, f"Lượt {n + 1}", prescan_share + side_share * n, side_share)

    return services.compare_models(
        settings, volume_id, specs, efforts=efforts, progress=side, cancel=cancel
    )
