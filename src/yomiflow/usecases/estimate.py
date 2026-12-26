"""Cost and time estimates before a paid run, from ratios measured on real runs.

Source sizes use the same chars/4 unit as the segmenter. The ratios below were measured on the
benchmark book (a school light novel, vol. 1; 2026-12-06):
Phase 2 on deepseek-flash over 18,726 source tokens used 15.9k uncached + 366k cache-hit input
and 44.2k output tokens (0.030 USD at off-peak prices); Phase 1 totals were taken over three
full runs of the 70.6k-token volume. Other models are priced with the same token counts, so the
figure is a guide, not a quote: a model that writes longer or caches less will differ.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.segment.structure import estimate_tokens
from yomiflow.infra.llm.price_cache import cached_prices_for
from yomiflow.infra.llm.pricing import ExtraPrices, cost_usd, price_for
from yomiflow.infra.llm.profiles import PLAN_KINDS, vendor_of
from yomiflow.infra.llm.types import Usage
from yomiflow.infra.store import repo
from yomiflow.usecases.config import ModelChoice, Settings

# Phase 2 (translate), tokens per 1,000 source tokens.
P2_MISS, P2_HIT, P2_OUT = 850, 19_500, 2_360
# AI review reading every line (source, translation, address pairs; the notebook is cached), sized
# on the requests for four real volumes of 61-74k source tokens; the answer names errors only.
READ_MISS, READ_HIT, READ_OUT = 4_200, 7_600, 150
# Phase 1 map, per 1,000 source tokens (the window it reads is the whole volume).
P1_MAP_MISS, P1_MAP_HIT, P1_MAP_OUT = 1_600, 460, 720
# Phase 1 cast and reduce do not grow with the book: fixed tokens per run (miss, hit, output).
P1_CAST = (21_000, 41_000, 650)
P1_REDUCE = (6_000, 7_000, 11_000)  # one call: ~12k in, ~10k out measured, plus fix-ups
# Wall time: 18.7k source tokens took 202 s with 3 chapters in parallel (deepseek-flash).
SECONDS_PER_KTOK = 10.8
MEASURED_PARALLEL = 3
# Once a model has this many translate calls in llm_call, its own speed (latency per output
# token over its latest SPEED_WINDOW calls) replaces deepseek-flash's.
MIN_SPEED_CALLS = 5
SPEED_WINDOW = 200
PHASE1_SECONDS_PER_KTOK = 3.0  # map calls are short and run in parallel; rough


class Estimate(BaseModel):
    volume_id: int
    source_tokens: int
    untranslated_tokens: int
    phase1_usd: float | None
    phase2_usd: float | None
    phase1_minutes: float
    phase2_minutes: float
    unpriced: list[str] = Field(default_factory=list)  # "provider:model" without a known price
    quota: list[str] = Field(default_factory=list)  # on a subscription: no money, no cap either
    phase1_done: bool = False  # the notebook exists: Phase 1 costs nothing more
    dry_run: bool = False  # every stage on the offline echo provider: free and instant
    local: list[str] = Field(default_factory=list)  # stages on a model running on this machine
    measured_speed: bool = False  # time from this model's own llm_call rows, not the default


def _extra(settings: Settings, choice: ModelChoice) -> ExtraPrices:
    profile = settings.providers.get(choice.provider)
    return profile.prices if profile is not None else None


def _fetched(settings: Settings, choice: ModelChoice) -> ExtraPrices:
    return cached_prices_for(settings.price_cache_file, choice.provider) or None


def _vendor(settings: Settings, choice: ModelChoice) -> str | None:
    return vendor_of(settings.providers.get(choice.provider))


def in_ollama_cloud(model: str) -> bool:
    """Like "gemma4:cloud", "gpt-oss:120b-cloud": asked through Ollama here, run on its servers.
    The tag says so: another server's "fiction-cloud" is only a name."""
    tag = model.partition(":")[2]
    return tag == "cloud" or tag.endswith("-cloud")


def is_local(settings: Settings, choice: ModelChoice) -> bool:
    """A model served on this machine (Ollama, LM Studio): it costs no money."""
    profile = settings.providers.get(choice.provider)
    return profile is not None and profile.is_local and not in_ollama_cloud(choice.model)


def serial_seconds_per_ktok(conn: sqlite3.Connection, choice: ModelChoice) -> float | None:
    """Phase 2 seconds per 1,000 source tokens, one chapter at a time, measured on this model's
    latest translate calls; None until it has MIN_SPEED_CALLS of them."""
    s = repo.model_speed(
        conn,
        provider=choice.provider,
        model=choice.model,
        purpose="translate.scene",
        last=SPEED_WINDOW,
    )
    if s.calls < MIN_SPEED_CALLS:
        return None
    return s.latency_ms / 1000 / s.output_tokens * P2_OUT


def uses_quota(settings: Settings, choice: ModelChoice) -> bool:
    """A subscription: its quota is not money, so the budget has nothing to count."""
    profile = settings.providers.get(choice.provider)
    return profile is not None and profile.kind in PLAN_KINDS


def costs_no_money(settings: Settings, choice: ModelChoice) -> bool:
    """On this machine, or on a subscription (which still uses up its quota)."""
    return is_local(settings, choice) or uses_quota(settings, choice)


def without_price(
    settings: Settings, models: Iterable[ModelChoice], now: datetime | None = None
) -> list[str]:
    """Those of ``models`` whose cost nobody can say beforehand: the reason for a missing price."""
    return sorted(
        {
            str(c)
            for c in models
            if not costs_no_money(settings, c)
            and price_for(
                c.model,
                now,
                _extra(settings, c),
                _vendor(settings, c),
                fetched=_fetched(settings, c),
            )
            is None
        }
    )


def on_quota(settings: Settings, models: Iterable[ModelChoice]) -> list[str]:
    """Those of ``models`` that run on a subscription."""
    return sorted({str(c) for c in models if uses_quota(settings, c)})


def _cost(
    model: str,
    miss: float,
    hit: float,
    out: float,
    now: datetime | None,
    extra: ExtraPrices,
    vendor: str | None = None,
    *,
    fetched: ExtraPrices = None,
) -> float | None:
    """Cost of that many tokens, or None when the model has no known price."""
    if price_for(model, now, extra, vendor, fetched=fetched) is None:
        return None
    usage = Usage(
        input_tokens=int(miss + hit),
        cache_miss_tokens=int(miss),
        cache_hit_tokens=int(hit),
        output_tokens=int(out),
    )
    return cost_usd(model, usage, now, extra, vendor, fetched=fetched)


def phase2_cost(
    model: str,
    source_tokens: int,
    *,
    now: datetime | None = None,
    extra: ExtraPrices = None,
    vendor: str | None = None,
    fetched: ExtraPrices = None,
) -> float | None:
    """Phase 2 cost of translating ``source_tokens`` with ``model`` (None: no known price)."""
    k = source_tokens / 1000
    return _cost(model, k * P2_MISS, k * P2_HIT, k * P2_OUT, now, extra, vendor, fetched=fetched)


def read_cost(
    settings: Settings, choice: ModelChoice, source_tokens: int, *, now: datetime | None = None
) -> float | None:
    """Cost of the AI review reading a whole volume (None: no known price)."""
    if costs_no_money(settings, choice):
        return 0.0
    k = source_tokens / 1000
    return _cost(
        choice.model,
        k * READ_MISS,
        k * READ_HIT,
        k * READ_OUT,
        now,
        _extra(settings, choice),
        _vendor(settings, choice),
        fetched=_fetched(settings, choice),
    )


def phase1_cost(
    settings: Settings,
    source_tokens: int,
    *,
    now: datetime | None = None,
    plan_usd: float | None = None,
) -> float | None:
    """Cost of one full Phase 1 run (cast + map + reduce); None if a model has no price.

    ``plan_usd`` stands for a stage on a subscription: 0 leaves the money of the others."""
    k = source_tokens / 1000
    m, r = settings.prescan_map, settings.prescan_reduce
    map_usd = (
        0.0
        if is_local(settings, m)
        else plan_usd
        if uses_quota(settings, m)
        else _cost(
            m.model,
            k * P1_MAP_MISS + P1_CAST[0],
            k * P1_MAP_HIT + P1_CAST[1],
            k * P1_MAP_OUT + P1_CAST[2],
            now,
            _extra(settings, m),
            _vendor(settings, m),
            fetched=_fetched(settings, m),
        )
    )
    reduce_usd = (
        0.0
        if is_local(settings, r)
        else plan_usd
        if uses_quota(settings, r)
        else _cost(
            r.model,
            *P1_REDUCE,
            now,
            _extra(settings, r),
            _vendor(settings, r),
            fetched=_fetched(settings, r),
        )
    )
    return None if map_usd is None or reduce_usd is None else map_usd + reduce_usd


def money_left(settings: Settings, est: Estimate) -> tuple[float | None, float | None]:
    """Phase 1 and Phase 2 of ``est`` in money alone: what a subscription does adds nothing.

    The estimate says None there. A plan names the subscription and still has to say what the
    paid models beside it cost."""
    p1 = est.phase1_usd
    if p1 is None:
        p1 = phase1_cost(settings, est.source_tokens, plan_usd=0.0)
    return p1, 0.0 if uses_quota(settings, settings.translate) else est.phase2_usd


def estimate_volume(
    conn: sqlite3.Connection,
    settings: Settings,
    volume_id: int,
    *,
    now: datetime | None = None,
    start_over: Literal["keep", "reread"] | None = None,
) -> Estimate:
    """What Phase 1 and the rest of Phase 2 would cost for this volume, and how long they take.

    ``start_over`` prices translating it all again (``reread``: with Phase 1), as if asked now."""
    segs = repo.list_segments(conn, volume_id=volume_id)
    done = repo.settled(repo.get_translations(conn, [s.id for s in segs]))
    if start_over is not None:
        done = {sid: tr for sid, tr in done.items() if tr.human_locked}
    if settings.translate.provider != repo.DRY_RUN_MODEL:
        # A paid run translates over what a --dry-run echoed (Translator.translate_volume).
        done = {sid: tr for sid, tr in done.items() if not repo.is_dry_run(tr)}
    lang = repo.get_volume(conn, volume_id).source_lang
    source = sum(estimate_tokens(s.plain_text, lang) for s in segs)
    todo = sum(estimate_tokens(s.plain_text, lang) for s in segs if s.id not in done)
    chapters_left = len({s.chapter_id for s in segs if s.id not in done})
    k_all, k_todo = source / 1000, todo / 1000

    m, r, t = settings.prescan_map, settings.prescan_reduce, settings.translate
    dry = all(c.provider == repo.DRY_RUN_MODEL for c in (m, r, t))
    p1_done = (
        None
        if start_over == "reread"
        else repo.prescan_done(conn, volume_id, dry_run=m.provider == repo.DRY_RUN_MODEL)
    )
    p1_needed = p1_done is None and not dry
    p1 = phase1_cost(settings, source, now=now) if p1_needed else 0.0
    p2 = (
        0.0
        if dry or is_local(settings, t)
        else None
        if uses_quota(settings, t)
        else phase2_cost(
            t.model,
            todo,
            now=now,
            extra=_extra(settings, t),
            vendor=_vendor(settings, t),
            fetched=_fetched(settings, t),
        )
    )
    stages = [*((m, r) if p1_needed else ()), *(() if dry else (t,))]
    profile = settings.providers.get(t.provider)
    limit = (profile.parallel_limit() if profile is not None else None) or settings.concurrency
    parallel = max(1, min(settings.concurrency, limit, chapters_left or 1))
    measured = None if dry else serial_seconds_per_ktok(conn, t)
    serial = measured if measured is not None else SECONDS_PER_KTOK * MEASURED_PARALLEL
    return Estimate(
        volume_id=volume_id,
        source_tokens=source,
        untranslated_tokens=todo,
        phase1_usd=p1,
        phase2_usd=p2,
        phase1_minutes=(
            k_all * PHASE1_SECONDS_PER_KTOK / max(1, settings.concurrency) / 60 + 1
            if p1_needed
            else 0.0
        ),
        phase2_minutes=0.0 if dry else k_todo * serial / parallel / 60,
        unpriced=without_price(settings, stages, now),
        quota=on_quota(settings, stages),
        phase1_done=p1_done is not None,
        dry_run=dry,
        local=sorted({str(c) for c in stages if is_local(settings, c)}),
        measured_speed=measured is not None,
    )
