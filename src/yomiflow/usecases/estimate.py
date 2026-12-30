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
from yomiflow.infra.llm.effort import level_sent
from yomiflow.infra.llm.price_cache import cached_prices_for, cached_reasoning_for
from yomiflow.infra.llm.pricing import ExtraPrices, cost_usd, price_for
from yomiflow.infra.llm.profiles import PLAN_KINDS, vendor_of
from yomiflow.infra.llm.types import Thinking, Usage
from yomiflow.infra.store import repo
from yomiflow.usecases.config import ModelChoice, Settings, effort_for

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
# Reasoning tokens on top of the answer, as (per 1,000 source tokens, fixed per run), at low,
# medium and high. ``off`` adds none. Measured with gemini-helium: low on real volumes of 61k source
# tokens; the other levels there for "read", else by the ratio between levels on three short stories
# (bench/story_bench.py tokens). High for "read" and all but low for "pronoun-fix" are carried over
# from a similar step. Models differ widely (DeepSeek once spent 10k on a scene at low, ADR-0005),
# so whoever shows such a price says that it is rough.
ReasoningStep = Literal[
    "prescan_map", "prescan_reduce", "translate", "pronoun-fix", "refine", "review", "read"
]
REASONING: dict[ReasoningStep, tuple[tuple[int, int], tuple[int, int], tuple[int, int]]] = {
    "prescan_map": ((107, 1_300), (245, 3_200), (757, 9_300)),  # fixed: the cast calls
    "prescan_reduce": ((0, 1_300), (0, 4_300), (0, 11_000)),
    "translate": ((640, 0), (1_650, 0), (5_500, 0)),
    "pronoun-fix": ((47, 0), (120, 0), (400, 0)),
    "refine": ((464, 0), (730, 0), (2_400, 0)),
    "review": ((155, 0), (285, 0), (640, 0)),
    "read": ((1_960, 0), (4_540, 0), (8_000, 0)),
}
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
    phase1_done: bool = False  # the notebook exists: only chapters that failed are read again
    phase1_failed: int = 0  # how many chapters that is; their price and time are in phase1_*
    phase1_tokens: int = 0  # source tokens Phase 1 still has to read
    dry_run: bool = False  # every stage on the offline echo provider: free and instant
    local: list[str] = Field(default_factory=list)  # stages on a model running on this machine
    reasoning: bool = False  # part of the price is reasoning, which is a rough guess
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
    """A model served on this machine (Ollama, LM Studio): it costs no money. One with a price in
    config.toml does: a gateway here (LiteLLM…) that passes the calls on."""
    profile = settings.providers.get(choice.provider)
    if profile is None or not profile.is_local or in_ollama_cloud(choice.model):
        return False
    price = profile.prices.get(choice.model)
    return price is None or not (price.input or price.output)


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


def call_price(
    settings: Settings, choice: ModelChoice, tokens_in: float, tokens_out: float
) -> float | None:
    """One call of about that size, or None when nobody knows the model's price."""
    profile = settings.providers.get(choice.provider)
    extra, vendor = (profile.prices if profile else None), vendor_of(profile)
    fetched = cached_prices_for(settings.price_cache_file, choice.provider) or None
    return _cost(choice.model, tokens_in, 0, tokens_out, None, extra, vendor, fetched=fetched)


def reasoning_tokens(
    settings: Settings,
    choice: ModelChoice,
    step: ReasoningStep,
    level: Thinking,
    source_tokens: float,
) -> float:
    """About how much ``choice`` reasons in ``step`` over that much text."""
    profile = settings.providers.get(choice.provider)
    if profile is None:
        return 0.0
    info = None
    if profile.thinking == "openrouter":
        info = cached_reasoning_for(settings.price_cache_file, choice.provider).get(choice.model)
        if info is None and choice.model in (_fetched(settings, choice) or {}):
            return 0.0  # its list says nothing of reasoning for this model: it has none
    # "off" too: a model that cannot stop gets its lowest level, and that is paid for.
    sent = level_sent(profile, choice.model, level, info)
    if sent == "off":
        return 0.0
    per_ktok, fixed = REASONING[step][("low", "medium", "high").index(sent)]
    return source_tokens / 1000 * per_ktok + fixed


def reasoning_cost(
    settings: Settings,
    choice: ModelChoice,
    step: ReasoningStep,
    level: Thinking,
    source_tokens: float,
    *,
    now: datetime | None = None,
) -> float | None:
    """What that reasoning costs: 0 without any, or on a model that costs no money."""
    tokens = reasoning_tokens(settings, choice, step, level, source_tokens)
    if not tokens or costs_no_money(settings, choice):
        return 0.0
    return _cost(
        choice.model,
        0,
        0,
        tokens,
        now,
        _extra(settings, choice),
        _vendor(settings, choice),
        fetched=_fetched(settings, choice),
    )


def reasons(
    settings: Settings, calls: Iterable[tuple[ModelChoice, ReasoningStep, Thinking]]
) -> bool:
    """One of these steps pays for reasoning: how much, nobody can say beforehand."""
    return any(
        reasoning_tokens(settings, choice, step, level, 1000) > 0
        and not costs_no_money(settings, choice)
        for choice, step, level in calls
    )


def reading_ahead(settings: Settings) -> list[tuple[ModelChoice, ReasoningStep, Thinking]]:
    """The two model steps of Phase 1 with their levels."""
    return [
        (settings.prescan_map, "prescan_map", effort_for(settings, "prescan_map")),
        (settings.prescan_reduce, "prescan_reduce", effort_for(settings, "prescan_reduce")),
    ]


def translate_cost(
    settings: Settings,
    choice: ModelChoice,
    source_tokens: float,
    *,
    level: Thinking = "off",
    now: datetime | None = None,
) -> float | None:
    """Cost of translating ``source_tokens`` with ``choice`` (0: none of it is money)."""
    if costs_no_money(settings, choice):
        return 0.0
    answer = phase2_cost(
        choice.model,
        round(source_tokens),
        now=now,
        extra=_extra(settings, choice),
        vendor=_vendor(settings, choice),
        fetched=_fetched(settings, choice),
    )
    reasoning = reasoning_cost(settings, choice, "translate", level, source_tokens, now=now)
    return None if answer is None or reasoning is None else answer + reasoning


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
    """Cost of the AI review reading a whole volume, reasoning apart (None: no known price)."""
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
    m_think, r_think = (
        reasoning_tokens(settings, *call, source_tokens) for call in reading_ahead(settings)
    )
    miss, hit, out = P1_REDUCE
    map_usd = (
        0.0
        if is_local(settings, m)
        else plan_usd
        if uses_quota(settings, m)
        else _cost(
            m.model,
            k * P1_MAP_MISS + P1_CAST[0],
            k * P1_MAP_HIT + P1_CAST[1],
            k * P1_MAP_OUT + P1_CAST[2] + m_think,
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
            miss,
            hit,
            out + r_think,
            now,
            _extra(settings, r),
            _vendor(settings, r),
            fetched=_fetched(settings, r),
        )
    )
    return None if map_usd is None or reduce_usd is None else map_usd + reduce_usd


def _phase1_minutes(settings: Settings, source_tokens: int) -> float:
    k = source_tokens / 1000
    m_think, r_think = (
        reasoning_tokens(settings, *call, source_tokens) for call in reading_ahead(settings)
    )
    reading = k * PHASE1_SECONDS_PER_KTOK * (1 + m_think / max(1.0, k * P1_MAP_OUT))
    # Merging the notebook is one call, about a minute without reasoning.
    return reading / max(1, settings.concurrency) / 60 + 1 + r_think / P1_REDUCE[2]


def money_left(settings: Settings, est: Estimate) -> tuple[float | None, float | None]:
    """Phase 1 and Phase 2 of ``est`` in money alone: what a subscription does adds nothing.

    The estimate says None there. A plan names the subscription and still has to say what the
    paid models beside it cost."""
    p1 = est.phase1_usd
    if p1 is None:
        p1 = phase1_cost(settings, est.phase1_tokens, plan_usd=0.0)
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
    segs = repo.segment_texts(conn, volume_id)
    done = repo.settled(repo.get_translations(conn, [sid for sid, _, _ in segs]))
    if start_over is not None:
        done = {sid: tr for sid, tr in done.items() if tr.human_locked}
    if settings.translate.provider != repo.DRY_RUN_MODEL:
        # A paid run translates over what a --dry-run echoed (Translator.translate_volume).
        done = {sid: tr for sid, tr in done.items() if not repo.is_dry_run(tr)}
    lang = repo.get_volume(conn, volume_id).source_lang
    tokens = {sid: estimate_tokens(text, lang) for sid, _, text in segs}
    source = sum(tokens.values())
    todo = sum(n for sid, n in tokens.items() if sid not in done)
    chapters_left = len({chapter for sid, chapter, _ in segs if sid not in done})
    k_todo = todo / 1000

    m, r, t = settings.prescan_map, settings.prescan_reduce, settings.translate
    level = effort_for(settings, "translate")
    dry = all(c.provider == repo.DRY_RUN_MODEL for c in (m, r, t))
    p1_done = (
        None
        if start_over == "reread"
        else repo.prescan_done(conn, volume_id, dry_run=m.provider == repo.DRY_RUN_MODEL)
    )
    failed = 0
    if p1_done is not None and not dry:  # a rerun reads the chapters that failed, then merges
        last = repo.latest_event(conn, volume_id=volume_id, kind="prescan.done")
        failed = len((last or {}).get("map_failed", []))
    to_read = source
    if p1_done is not None:
        chapters = len(repo.list_chapters(conn, volume_id))
        to_read = round(source * min(1.0, failed / max(1, chapters)))
    p1_needed = (p1_done is None or failed > 0) and not dry
    p1 = phase1_cost(settings, to_read, now=now) if p1_needed else 0.0
    p2 = (
        0.0
        if dry or is_local(settings, t)
        else None
        if uses_quota(settings, t)
        else translate_cost(settings, t, todo, level=level, now=now)
    )
    stages = [*((m, r) if p1_needed else ()), *(() if dry else (t,))]
    profile = settings.providers.get(t.provider)
    limit = (profile.parallel_limit() if profile is not None else None) or settings.concurrency
    parallel = max(1, min(settings.concurrency, limit, chapters_left or 1))
    measured = None if dry else serial_seconds_per_ktok(conn, t)
    serial = measured if measured is not None else SECONDS_PER_KTOK * MEASURED_PARALLEL
    # Both speeds are for an answer of P2_OUT tokens; a model writes its reasoning at that speed.
    serial *= 1 + reasoning_tokens(settings, t, "translate", level, 1000) / P2_OUT
    return Estimate(
        volume_id=volume_id,
        source_tokens=source,
        untranslated_tokens=todo,
        phase1_usd=p1,
        phase2_usd=p2,
        phase1_minutes=_phase1_minutes(settings, to_read) if p1_needed else 0.0,
        phase2_minutes=0.0 if dry else k_todo * serial / parallel / 60,
        unpriced=without_price(settings, stages, now),
        quota=on_quota(settings, stages),
        phase1_done=p1_done is not None,
        phase1_failed=failed,
        phase1_tokens=to_read if p1_needed else 0,
        dry_run=dry,
        local=sorted({str(c) for c in stages if is_local(settings, c)}),
        reasoning=reasons(
            settings,
            [
                *(reading_ahead(settings) if p1_needed else ()),
                *([(t, "translate", level)] if todo and not dry else ()),
            ],
        ),
        measured_speed=measured is not None,
    )
