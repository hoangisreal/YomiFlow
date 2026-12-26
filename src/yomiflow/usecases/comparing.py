"""Models side by side on one sample chapter, judged blind (ADR-0020): cost question and run.

Reading ahead, when the notebook is new, is the pipeline's own first step; the translations
are ``services.compare_models``.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

from pydantic import BaseModel

from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import coded
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings, effort_for
from yomiflow.usecases.estimate import (
    is_local,
    money_left,
    on_quota,
    reading_ahead,
    reasons,
    translate_cost,
    without_price,
)
from yomiflow.usecases.pipeline import LABELS, PipelineError, Progress
from yomiflow.usecases.planning import RANGE, _needs_prescan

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
    # One trial chapter with the volume's own translate model, to compare the price with (None:
    # a model without a known price, or a subscription does some of it).
    sample_low_usd: float | None
    sample_high_usd: float | None
    cap_usd: float | None
    spent_usd: float
    local: bool  # every model (and reading ahead, when needed) runs on this machine
    unpriced: list[str]
    quota: list[str]  # models on a subscription, which no cap counts or stops
    reasoning: bool = False  # as in PipelinePlan
    ready: bool
    not_ready: list[services.StageReadiness]


def compare_plan(
    settings: Settings,
    volume_id: int,
    specs: Sequence[str],
    efforts: Sequence[Thinking | None] = (),
) -> ComparePlan:
    """What :func:`compare` will cost, from the same estimate as the volume plan."""
    sides = services.compare_routes(settings, specs, efforts)
    choices = [choice for choice, _ in sides]
    est = services.estimate(settings, volume_id)
    sample = services.sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        spent = repo.volume_cost(conn, volume_id).cost_usd
    needs_prescan = _needs_prescan(settings, volume_id)
    p1 = money_left(settings, est)[0] if needs_prescan else 0.0
    tokens = est.source_tokens * sample.share
    costs = [translate_cost(settings, choice, tokens, level=level) for choice, level in sides]
    own_level = effort_for(settings, "translate")
    own = translate_cost(settings, settings.translate, tokens, level=own_level)
    total = None if p1 is None or None in costs else p1 + sum(c or 0.0 for c in costs)
    # Next to a subscription the money alone is no price of a trial: it could even be 0.
    first = (settings.prescan_map, settings.prescan_reduce) if needs_prescan else ()
    no_trial = p1 is None or own is None or bool(on_quota(settings, [*first, settings.translate]))
    trial = None if no_trial else (p1 or 0.0) + (own or 0.0)
    readiness = services.compare_readiness(settings, choices)
    if needs_prescan:
        readiness += services.stage_readiness(settings, services.PRESCAN_STAGES)
    # Not settings.translate: a comparison never calls it for itself.
    stages = [
        *first,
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
        reasoning=reasons(
            settings,
            [
                *(reading_ahead(settings) if needs_prescan else ()),
                *[(choice, "translate", level) for choice, level in sides],
            ],
        ),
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
    # A bad list fails before anything is paid.
    count = len(services.compare_routes(settings, specs, efforts))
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
