"""Price tables, DeepSeek off-peak boundaries, cost calculation and Budget concurrency."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone

import pytest

from yomiflow.infra.llm.errors import BudgetExceededError, TransientError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import (
    Budget,
    Price,
    cost_usd,
    estimate_cost,
    has_offpeak,
    is_deepseek_offpeak,
    price_for,
    seconds_until_offpeak,
)
from yomiflow.infra.llm.profiles import ModelPrice
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.shared.errors import Cancelled, code_of


@pytest.mark.parametrize(
    ("when", "expected"),
    [
        # Monday 2026-12-21 peak windows: [01:00, 04:00) and [06:00, 10:00) UTC.
        (datetime(2026, 12, 21, 0, 59, tzinfo=UTC), True),
        (datetime(2026, 12, 21, 1, 0, tzinfo=UTC), False),
        (datetime(2026, 12, 21, 3, 59, tzinfo=UTC), False),
        (datetime(2026, 12, 21, 4, 0, tzinfo=UTC), True),
        (datetime(2026, 12, 21, 5, 59, tzinfo=UTC), True),
        (datetime(2026, 12, 21, 6, 0, tzinfo=UTC), False),
        (datetime(2026, 12, 21, 9, 59, tzinfo=UTC), False),
        (datetime(2026, 12, 21, 10, 0, tzinfo=UTC), True),
        # Saturday & Sunday are always off-peak even during weekday peak hours.
        (datetime(2026, 12, 19, 2, 0, tzinfo=UTC), True),
        (datetime(2026, 12, 20, 8, 0, tzinfo=UTC), True),
        # Non-UTC timezone converts to UTC (08:30+07:00 == 01:30 UTC -> peak).
        (datetime(2026, 12, 21, 8, 30, tzinfo=timezone(timedelta(hours=7))), False),
    ],
)
def test_deepseek_offpeak_exact_boundaries(when: datetime, expected: bool) -> None:
    assert is_deepseek_offpeak(when) is expected


def test_seconds_until_offpeak_measures_exact_wait() -> None:
    # Already off-peak -> 0
    assert seconds_until_offpeak(datetime(2026, 12, 21, 4, 0, tzinfo=UTC)) == 0.0
    # 03:59:30 UTC -> 30s until 04:00:00 UTC
    assert seconds_until_offpeak(datetime(2026, 12, 21, 3, 59, 30, tzinfo=UTC)) == 30.0
    # 06:00:00 UTC -> 4 hours until 10:00:00 UTC
    assert seconds_until_offpeak(datetime(2026, 12, 21, 6, 0, 0, tzinfo=UTC)) == 4 * 3600.0


def test_has_offpeak_only_applies_to_direct_deepseek_or_unknown_vendor() -> None:
    assert has_offpeak("deepseek-flash", "deepseek") is True
    assert has_offpeak("deepseek-v4-pro", None) is True
    assert has_offpeak("deepseek-flash", "openrouter") is False
    assert has_offpeak("gemini-3.8-flash", "gemini") is False


def test_price_for_extra_aliases_effective_dates_and_offpeak() -> None:
    peak = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    off = datetime(2026, 12, 21, 4, 0, tzinfo=UTC)

    # Custom extra prices take precedence and default cached_input to input when omitted.
    extra = {
        "custom-a": ModelPrice(input=2.0, cached_input=0.5, output=8.0),
        "custom-b": ModelPrice(input=1.5, cached_input=None, output=6.0),
    }
    assert price_for("custom-a", peak, extra=extra) == Price(2.0, 0.5, 8.0)
    assert price_for("custom-b", peak, extra=extra) == Price(1.5, 1.5, 6.0)

    # Alias resolves to built-in DeepSeek price, halved at off-peak only for direct vendor.
    p_peak = price_for("deepseek-v4-flash", peak, vendor="deepseek")
    p_off = price_for("deepseek-v4-flash", off, vendor="deepseek")
    p_gw = price_for("deepseek-v4-flash", off, vendor="openrouter")
    assert p_peak == Price(0.30, 0.006, 1.20)
    assert p_off == Price(0.15, 0.003, 0.60)
    assert p_gw == p_peak

    # Date-versioned pricing for gemini-3.8-flash: before earliest, between, on boundary.
    before_first = datetime(2026, 1, 1, tzinfo=UTC)
    on_first = datetime(2026, 9, 1, tzinfo=UTC)
    day_before_bump = datetime(2026, 12, 31, tzinfo=UTC)
    on_bump = datetime(2027, 1, 1, tzinfo=UTC)
    assert price_for("gemini-3.8-flash", before_first) == Price(0.75, 0.075, 3.75)
    assert price_for("gemini-3.8-flash", on_first) == Price(0.75, 0.075, 3.75)
    assert price_for("gemini-3.8-flash", day_before_bump) == Price(0.75, 0.075, 3.75)
    assert price_for("gemini-3.8-flash", on_bump) == Price(1.50, 0.15, 7.50)

    assert price_for("totally-unknown-model", peak) is None


def test_cost_usd_and_estimate_cost_cover_cache_and_reasoning_boundaries() -> None:
    peak = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    assert cost_usd("unknown-model", Usage(input_tokens=1000, output_tokens=500), peak) == 0.0

    # Derived cache miss when cache_miss_tokens=0: miss = max(input - hit, 0).
    u_derived = Usage(input_tokens=1_000_000, cache_hit_tokens=600_000, output_tokens=500_000)
    expected = (400_000 * 0.30 + 600_000 * 0.006 + 500_000 * 1.20) / 1_000_000
    assert cost_usd("deepseek-flash", u_derived, peak) == pytest.approx(expected)

    # Reasoning tokens are added ONLY when strictly greater than output_tokens.
    u_eq = Usage(input_tokens=0, output_tokens=100_000, reasoning_tokens=100_000)
    u_gt = Usage(input_tokens=0, output_tokens=100_000, reasoning_tokens=100_001)
    assert cost_usd("deepseek-flash", u_eq, peak) == pytest.approx(100_000 * 1.20 / 1_000_000)
    assert cost_usd("deepseek-flash", u_gt, peak) == pytest.approx(200_001 * 1.20 / 1_000_000)

    # estimate_cost assumes 0 cache hits (worst-case input price).
    extra = {"m": ModelPrice(input=2.0, cached_input=0.1, output=4.0)}
    assert estimate_cost("m", 500_000, 250_000, extra=extra) == pytest.approx(2.0)


def test_budget_boundaries_settle_and_concurrency() -> None:
    # Unlimited budget accepts arbitrarily large reservations.
    unlimited = Budget(None)
    assert unlimited.reserve(999.0) == 999.0
    unlimited.settle(999.0, 1.0)
    assert unlimited.spent_usd == pytest.approx(1.0)

    # Exact cap boundary: spent + est == limit passes; exceeding raises coded BudgetExceededError.
    cap = Budget(1.0, spent_usd=0.6)
    cap.settle(cap.reserve(0.4), 0.0)
    assert cap.spent_usd == pytest.approx(0.6)
    with pytest.raises(BudgetExceededError) as err:
        cap.reserve(0.4001)
    assert code_of(err.value) == ("budget_exceeded", {"limit": "1.00"})
    assert cap.spent_usd == pytest.approx(0.6)

    held = cap.reserve(0.4)
    assert cap.spent_usd == pytest.approx(1.0)
    cap.settle(held, 0.1)
    assert cap.spent_usd == pytest.approx(0.7)

    # Multi-threaded reservations must never let total reserved exceed limit_usd.
    shared = Budget(1.0)
    barrier = threading.Barrier(12)
    wins = 0
    wins_lock = threading.Lock()

    def worker() -> None:
        nonlocal wins
        barrier.wait()
        try:
            shared.reserve(0.25)
        except BudgetExceededError:
            return
        with wins_lock:
            wins += 1

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wins == 4
    assert shared.spent_usd == pytest.approx(1.0)


def _priced_runner(
    budget: Budget, provider: MockProvider, cancel: threading.Event | None = None
) -> LLMRunner:
    # 1000 output tokens may cost 0.60 USD; the replies below use a sixth of them.
    prices = {"m": ModelPrice(input=0.0, cached_input=0.0, output=600.0)}
    return LLMRunner(provider, budget=budget, fetched_prices=prices, cancel=cancel)


_ASK = LLMRequest(model="m", messages=(Message(role="user", content="q"),), max_output_tokens=1000)


def test_a_call_waits_for_the_room_others_only_reserved() -> None:
    at_once: list[int] = []

    class Slow(MockProvider):
        def complete(self, request: LLMRequest) -> LLMResult:
            at_once.append(1)
            time.sleep(0.05)
            at_once.append(-1)
            usage = Usage(output_tokens=160)
            return LLMResult(provider="mock", model="m", text="a", usage=usage)

    budget = Budget(1.0)
    runner = _priced_runner(budget, Slow())
    # One after the other they all fit: 0.096 each, and before the fifth 0.384 + 0.60 < 1.
    with ThreadPoolExecutor(5) as pool:
        calls = [pool.submit(runner.complete, _ASK, purpose="t") for _ in range(5)]
    assert [c.result().text for c in calls] == ["a"] * 5
    assert at_once == [1, -1] * 5  # two worst cases never fit, so two calls never ran together
    assert budget.spent_usd == pytest.approx(5 * 0.096)
    with pytest.raises(BudgetExceededError):
        runner.complete(_ASK, purpose="t")


def _billed(output_tokens: int) -> TransientError:
    err = TransientError("busy")
    err.usage = Usage(output_tokens=output_tokens)
    return err


def test_a_billed_try_waits_for_the_room_others_only_reserved() -> None:
    both = threading.Barrier(2)
    tries: list[int] = []

    class Failing(MockProvider):
        def complete(self, request: LLMRequest) -> LLMResult:
            tries.append(1)
            if len(tries) <= 2:
                both.wait(5)
                raise _billed(170)
            return LLMResult(provider="mock", model="m", text="a", usage=Usage(output_tokens=170))

    # 0.45 each may be spent. Once both first tries were billed (0.10 each), only one fits at a
    # time: the other waits for it, and the two never wait for each other.
    budget = Budget(1.0)
    runner = _priced_runner(budget, Failing())
    runner.retry = RetryPolicy(sleep=lambda _s: None)
    ask = _ASK.model_copy(update={"max_output_tokens": 750})
    with ThreadPoolExecutor(2) as pool:
        calls = [pool.submit(runner.complete, ask, purpose="t") for _ in range(2)]
    assert [c.result().text for c in calls] == ["a"] * 2
    assert budget.spent_usd == pytest.approx(4 * 0.102)


def test_a_billed_try_with_no_room_left_ends_and_is_counted_once() -> None:
    budget = Budget(1.0)
    failing = MockProvider([_billed(1000), "a"])
    runner = _priced_runner(budget, failing)
    runner.retry = RetryPolicy(sleep=lambda _s: None)
    with pytest.raises(BudgetExceededError):
        runner.complete(_ASK, purpose="t")
    assert len(failing.calls) == 1
    assert budget.spent_usd == pytest.approx(0.6)
    assert (budget._held, budget._open) == (0.0, 0)  # or later calls wait wrongly


def test_a_billed_try_counts_even_when_it_cannot_be_recorded() -> None:
    def full_disk(_call: object) -> None:
        raise OSError("disk full")

    budget = Budget(1.0)
    runner = _priced_runner(budget, MockProvider([_billed(170)]))
    runner.recorder = full_disk
    with pytest.raises(OSError):
        runner.complete(_ASK, purpose="t")
    assert budget.spent_usd == pytest.approx(0.102)


def test_a_plan_spends_no_money_whatever_its_model_is_called() -> None:
    class Plan(MockProvider):
        subscription = True

    costs: list[float] = []
    budget = Budget(0.001)
    runner = LLMRunner(
        Plan(["a", _billed(1000), "b"]),
        budget=budget,
        retry=RetryPolicy(sleep=lambda _s: None),
        recorder=lambda call: costs.append(call.cost_usd),
    )
    ask = _ASK.model_copy(update={"model": "gemini-3.8-flash"})
    assert price_for(ask.model) is not None  # the API sells one of the same name
    assert [runner.complete(ask, purpose="t").text for _ in range(2)] == ["a", "b"]
    assert budget.spent_usd == 0 and costs == [0.0] * 3


def test_the_wait_for_room_ends_when_the_others_did_spend_it() -> None:
    budget = Budget(1.0)
    first = budget.reserve(0.6)
    threading.Timer(0.05, budget.settle, (first, 0.5)).start()
    with pytest.raises(BudgetExceededError):
        budget.reserve(0.6, lambda: False)
    assert budget.spent_usd == pytest.approx(0.5)  # it did wait for the first to settle
    with pytest.raises(BudgetExceededError):  # what is spent leaves no room: nothing to wait for
        budget.settle(budget.reserve(0.3), 0.3)
        budget.reserve(0.3, lambda: False)


@pytest.mark.parametrize("room_too", [False, True])
def test_a_stop_ends_the_wait_for_room(room_too: bool) -> None:
    cancel = threading.Event()
    budget = Budget(1.0)
    held = budget.reserve(0.6)
    mock = MockProvider()

    def stop() -> None:
        cancel.set()
        if room_too:  # the call on its way ends before the waiting one looks at the stop
            budget.settle(held, 0.1)

    threading.Timer(0.05, stop).start()
    with pytest.raises(Cancelled):
        _priced_runner(budget, mock, cancel).complete(_ASK, purpose="t")
    assert not mock.calls
    assert budget.spent_usd == pytest.approx(0.1 if room_too else 0.6)


def test_cost_usd_cache_write() -> None:
    peak = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    extra = {
        "anthropic-like": ModelPrice(input=3.0, cached_input=0.3, cache_write=3.75, output=15.0)
    }
    u = Usage(
        input_tokens=1_000_000,
        cache_hit_tokens=200_000,
        cache_write_tokens=300_000,
        output_tokens=100_000,
    )
    # miss = 500k * 3.0 + hit = 200k * 0.3 + write = 300k * 3.75 + out = 100k * 15.0
    expected = (500_000 * 3.0 + 200_000 * 0.3 + 300_000 * 3.75 + 100_000 * 15.0) / 1_000_000
    assert cost_usd("anthropic-like", u, peak, extra=extra) == pytest.approx(expected)
    # Without explicit cache_write price, write tokens fall back to input_miss (never undercounted).
    no_write = {"m": ModelPrice(input=2.0, cached_input=0.2, output=8.0)}
    assert cost_usd(
        "m",
        Usage(input_tokens=1_000_000, cache_write_tokens=400_000, output_tokens=0),
        peak,
        extra=no_write,
    ) == pytest.approx(2.0)
