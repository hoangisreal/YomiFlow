"""Retry with backoff + metering around a provider.

This is the only place that retries: SDK clients are built with their own retries off.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from yomiflow.llm.base import Provider
from yomiflow.llm.errors import LLMError, RateLimitError, TransientError, TruncatedError
from yomiflow.llm.pricing import Budget, cost_usd, estimate_cost, price_for
from yomiflow.llm.profiles import ProviderProfile, vendor_of
from yomiflow.llm.types import LLMRequest, LLMResult

logger = logging.getLogger(__name__)

# (purpose, result or None, cost, error type name or None)
Recorder = Callable[[str, str, str, LLMResult | None, float, str | None], None]


@dataclass
class RetryPolicy:
    attempts: int = 6
    base_delay: float = 2.0
    max_delay: float = 90.0
    sleep: Callable[[float], None] = time.sleep
    rng: random.Random = field(default_factory=random.Random)

    def delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self.max_delay)
        # Full jitter keeps parallel chapter workers from retrying in lockstep.
        return self.rng.uniform(0, min(self.max_delay, self.base_delay * 2**attempt))


class LLMRunner:
    """A provider + model choice with retries, a budget and a usage recorder."""

    def __init__(
        self,
        provider: Provider,
        *,
        budget: Budget | None = None,
        retry: RetryPolicy | None = None,
        recorder: Recorder | None = None,
    ) -> None:
        self.provider = provider
        self.budget = budget or Budget(None)
        self.retry = retry or RetryPolicy()
        self.recorder = recorder
        # Profiles of OpenAI-compatible providers carry user-declared prices (config.toml).
        self.prices = getattr(provider, "prices", None)
        # Off-peak discounts only on the vendor's own API (a mock or test provider: not known).
        profile = getattr(provider, "profile", None)
        self.vendor = vendor_of(profile) if isinstance(profile, ProviderProfile) else None
        self._warned_unpriced: set[str] = set()

    def _check_priced(self, model: str) -> None:
        if (
            model in self._warned_unpriced
            or self.budget.limit_usd is None
            or self.provider.name in {"echo", "mock"}
            # Plan quota, not money: the budget has nothing to count.
            or getattr(self.provider, "subscription", False)
            or price_for(model, extra=self.prices, vendor=self.vendor) is not None
        ):
            return
        self._warned_unpriced.add(model)
        logger.warning(
            "%s:%s has no price, so its calls count as 0 USD and the %.2f USD budget cannot "
            'stop them. Add [providers.%s.prices."%s"] to config.toml and set a spend limit '
            "with the vendor.",
            self.provider.name,
            model,
            self.budget.limit_usd,
            self.provider.name,
            model,
        )

    def complete(self, request: LLMRequest, *, purpose: str) -> LLMResult:
        self._check_priced(request.model)
        chars = sum(len(m.content) for m in request.messages)
        reserved = self.budget.reserve(
            estimate_cost(
                request.model,
                chars // 3,
                request.max_output_tokens or chars // 3,
                self.prices,
                self.vendor,
            )
        )
        request = self._fit_caps(request)
        spent = 0.0
        try:
            result = self._attempts(request, purpose)
            spent = cost_usd(request.model, result.usage, extra=self.prices, vendor=self.vendor)
        except TruncatedError as exc:
            # Billed although unusable: count it so the budget sees the real spend.
            if exc.usage is not None:
                spent = cost_usd(request.model, exc.usage, extra=self.prices, vendor=self.vendor)
            raise
        finally:
            self.budget.settle(reserved, spent)
        self._record(purpose, request.model, result, spent, None)
        return result

    def _fit_caps(self, request: LLMRequest) -> LLMRequest:
        """Drop parameters the model rejects (SIWC refuses temperature/max_output_tokens)."""
        profile = getattr(self.provider, "profile", None)
        if not isinstance(profile, ProviderProfile):
            return request
        caps = profile.caps_for(request.model)
        drop: dict[str, None] = {}
        if not caps.temperature and request.temperature is not None:
            drop["temperature"] = None
        if not caps.max_output_tokens and request.max_output_tokens is not None:
            drop["max_output_tokens"] = None
        return request.model_copy(update=drop) if drop else request

    def _attempts(self, request: LLMRequest, purpose: str) -> LLMResult:
        last: LLMError | None = None
        for attempt in range(self.retry.attempts):
            try:
                result = self.provider.complete(request)
            except (RateLimitError, TransientError) as exc:
                last = exc
                if attempt == self.retry.attempts - 1:
                    break  # out of attempts: report now instead of waiting for nothing
                wait = self.retry.delay(
                    attempt, exc.retry_after if isinstance(exc, RateLimitError) else None
                )
                logger.warning(
                    "%s %s: %s (attempt %d), retrying in %.1fs",
                    self.provider.name,
                    purpose,
                    type(exc).__name__,
                    attempt + 1,
                    wait,
                )
                self.retry.sleep(wait)
                continue
            except TruncatedError as exc:
                usage = exc.usage
                partial = (
                    LLMResult(
                        provider=self.provider.name, model=request.model, text="", usage=usage
                    )
                    if usage is not None
                    else None
                )
                cost = (
                    cost_usd(request.model, usage, extra=self.prices, vendor=self.vendor)
                    if usage
                    else 0.0
                )
                self._record(purpose, request.model, partial, cost, type(exc).__name__)
                raise
            except LLMError as exc:
                self._record(purpose, request.model, None, 0.0, type(exc).__name__)
                raise
            return result
        assert last is not None
        self._record(purpose, request.model, None, 0.0, type(last).__name__)
        raise last

    def _record(
        self, purpose: str, model: str, result: LLMResult | None, cost: float, error: str | None
    ) -> None:
        if self.recorder is not None:
            self.recorder(purpose, self.provider.name, model, result, cost, error)
