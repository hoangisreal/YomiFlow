"""Price table, DeepSeek off-peak window, cost estimate and budget cap.

Prices are USD per 1M tokens, copied from the official pages on 2026-12-06:
api-docs.deepseek.com/quick_start/pricing and ai.google.dev/gemini-api/docs/pricing.
Re-check them before a large run; they change.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from yomiflow.infra.llm.errors import BudgetExceededError
from yomiflow.infra.llm.types import Usage
from yomiflow.shared.errors import Cancelled, coded

if TYPE_CHECKING:
    from yomiflow.infra.llm.profiles import ModelPrice

ExtraPrices = Mapping[str, "ModelPrice"] | None


@dataclass(frozen=True, slots=True)
class Price:
    input_miss: float
    input_hit: float
    output: float
    input_write: float | None = None


# (valid_from, price); the last entry whose date has passed applies.
PRICES: dict[str, list[tuple[date, Price]]] = {
    "deepseek-flash": [(date(2026, 10, 17), Price(0.30, 0.006, 1.20))],
    "deepseek-v4-pro": [(date(2026, 8, 13), Price(1.32, 0.044, 3.96))],
    "gemini-3.8-flash": [
        (date(2026, 9, 1), Price(0.75, 0.075, 3.75)),
        (date(2027, 1, 1), Price(1.50, 0.15, 7.50)),
    ],
}
ALIASES = {"deepseek-v4-flash": "deepseek-flash"}

# DeepSeek peak hours (UTC, Mon-Fri): 01-04 and 06-10. Off-peak is half price.
_DEEPSEEK_PEAK = ((1, 4), (6, 10))


def is_deepseek_offpeak(now: datetime) -> bool:
    now = now.astimezone(UTC)
    if now.weekday() >= 5:
        return True
    return not any(start <= now.hour < end for start, end in _DEEPSEEK_PEAK)


def seconds_until_offpeak(now: datetime) -> float:
    """0 when DeepSeek's half-price window is open, else seconds to its start (minute steps)."""
    start = now.astimezone(UTC).replace(second=0, microsecond=0)
    for minutes in range(3 * 24 * 60):  # a weekend is never more than ~3 days away
        moment = start + timedelta(minutes=minutes)
        if is_deepseek_offpeak(moment):
            return max(0.0, (moment - now.astimezone(UTC)).total_seconds())
    return 0.0


def has_offpeak(model: str, vendor: str | None) -> bool:
    """DeepSeek's half-price window is its own API's: a gateway serving the same model id bills
    its own way (``vendor`` from ``profiles.vendor_of``; None = not known, as before)."""
    return model.startswith("deepseek") and vendor in (None, "deepseek")


def _to_price(mp: ModelPrice) -> Price:
    cached = mp.cached_input if mp.cached_input is not None else mp.input
    return Price(
        mp.input,
        cached,
        mp.output,
        input_write=mp.cache_write,
    )


def _builtin_table(model: str) -> list[tuple[date, Price]] | None:
    """Exact match, alias, then stripped ``vendor/`` suffix for gateways serving known models."""
    table = PRICES.get(ALIASES.get(model, model))
    if table:
        return table
    if "/" in model:
        bare = model.rsplit("/", 1)[-1]
        return PRICES.get(ALIASES.get(bare, bare))
    return None


def price_for(
    model: str,
    now: datetime | None = None,
    extra: ExtraPrices = None,
    vendor: str | None = None,
    *,
    fetched: ExtraPrices = None,
) -> Price | None:
    """Price precedence: user profile (config.toml) → prices fetched from the provider's
    ``GET /models`` cache → built-in list price (exact, alias, or stripped ``vendor/`` suffix).
    A gateway serving the same model id gets that list price as a floor (so the budget still
    stops it) but never DeepSeek's off-peak discount."""
    if extra and model in extra:
        return _to_price(extra[model])
    if fetched and model in fetched:
        return _to_price(fetched[model])
    now = now or datetime.now(UTC)
    table = _builtin_table(model)
    if not table:
        return None
    current = None
    for valid_from, price in table:
        if now.date() >= valid_from:
            current = price
    current = current or table[0][1]
    if has_offpeak(model, vendor) and is_deepseek_offpeak(now):
        return Price(current.input_miss / 2, current.input_hit / 2, current.output / 2)
    return current


def cost_usd(
    model: str,
    usage: Usage,
    now: datetime | None = None,
    extra: ExtraPrices = None,
    vendor: str | None = None,
    *,
    fetched: ExtraPrices = None,
) -> float:
    # Prefer the exact USD billed by the provider when it reports usage.cost (e.g. OpenRouter).
    if usage.cost_usd is not None:
        return usage.cost_usd
    price = price_for(model, now, extra, vendor, fetched=fetched)
    if price is None:
        return 0.0
    hit = usage.cache_hit_tokens
    write = usage.cache_write_tokens
    miss = usage.cache_miss_tokens or max(usage.input_tokens - hit - write, 0)
    write_rate = price.input_write if price.input_write is not None else price.input_miss
    out = usage.output_tokens + (
        usage.reasoning_tokens if usage.reasoning_tokens > usage.output_tokens else 0
    )
    return (
        miss * price.input_miss + hit * price.input_hit + write * write_rate + out * price.output
    ) / 1_000_000


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    extra: ExtraPrices = None,
    vendor: str | None = None,
    *,
    fetched: ExtraPrices = None,
) -> float:
    """Worst case (no cache hit) cost of a call, used before sending it."""
    return cost_usd(
        model,
        Usage(
            input_tokens=input_tokens, cache_miss_tokens=input_tokens, output_tokens=output_tokens
        ),
        extra=extra,
        vendor=vendor,
        fetched=fetched,
    )


BUDGET_POLL_S = 0.2  # how often a call that waits for room looks whether the job was stopped


class Budget:
    """Thread-safe spending cap shared by every call of a run."""

    def __init__(self, limit_usd: float | None, spent_usd: float = 0.0) -> None:
        self.limit_usd = limit_usd
        self.spent_usd = spent_usd
        self._lock = threading.Condition()
        self._held, self._open = 0.0, 0  # the part of spent_usd only reserved, by how many calls

    def reserve(self, estimate: float, stopped: Callable[[], bool] | None = None) -> float:
        """Hold ``estimate`` until :meth:`settle`, so parallel calls cannot all pass the cap.

        Estimates are worst cases, and most calls cost far less. With ``stopped``, a call that
        only lacks what others still hold waits for them instead of ending the run, and raises
        ``Cancelled`` once ``stopped()``. Never pass it while you hold a reservation yourself.
        """
        with self._lock:
            while self.limit_usd is not None and self.spent_usd + estimate > self.limit_usd:
                lacks_only_held = self.spent_usd - self._held + estimate <= self.limit_usd
                if stopped is not None and self._open and lacks_only_held:
                    self._lock.wait(BUDGET_POLL_S)
                    if stopped():  # also when there is room now
                        raise Cancelled
                    continue
                raise coded(
                    BudgetExceededError(
                        f"sắp vượt ngân sách {self.limit_usd:.2f} USD (đã tiêu "
                        f"{self.spent_usd:.4f}, lượt gọi kế tốn tới {estimate:.4f})"
                    ),
                    "budget_exceeded",
                    limit=f"{self.limit_usd:.2f}",
                )
            self.spent_usd += estimate
            self._held += estimate
            self._open += 1
            return estimate

    def settle(self, reserved: float, actual: float) -> None:
        with self._lock:
            self.spent_usd += actual - reserved
            self._open -= 1
            self._held = self._held - reserved if self._open else 0.0  # no rounding is left over
            self._lock.notify_all()

    def charge(self, amount: float) -> None:
        with self._lock:
            self.spent_usd += amount

    def renew(self, reserved: float, stopped: Callable[[], bool]) -> None:
        """Hold ``reserved`` again for the next try of a call that was charged for the last one,
        waiting for room like a new call. It gives its hold back first: two calls that wait for
        each other's would never go on."""
        self.settle(reserved, 0.0)
        try:
            self.reserve(reserved, stopped)
        except BaseException:
            with self._lock:  # the caller still settles what it holds
                self.spent_usd += reserved
                self._held += reserved
                self._open += 1
            raise
