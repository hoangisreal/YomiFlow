"""Retry with backoff + metering around a provider.

This is the only place that retries: SDK clients are built with their own retries off.
"""

from __future__ import annotations

import contextlib
import logging
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field

from yomiflow.infra.llm.base import Provider
from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    FailedCall,
    LLMError,
    NetworkDownError,
    NoModelCallError,
    ProviderError,
    RateLimitError,
    RefusalError,
    TransientError,
    TruncatedError,
    llm_error_code,
)
from yomiflow.infra.llm.pricing import Budget, ExtraPrices, cost_usd, estimate_cost, price_for
from yomiflow.infra.llm.profiles import ProviderProfile, vendor_of
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Thinking
from yomiflow.infra.llm.vendor_text import mask
from yomiflow.shared.errors import Cancelled, code_of

logger = logging.getLogger(__name__)

DETAIL_MAX = 500  # of an error's text, per recorded call


@dataclass(frozen=True)
class CallRecord:
    """One finished call, answered or given up: a row of ``llm_call``."""

    purpose: str
    provider: str
    model: str
    result: LLMResult | None  # also set, without text, for a billed refusal or cut-off reply
    cost_usd: float
    attempts: int
    latency_ms: int
    error: str | None  # the error's class
    error_code: str | None
    error_detail: str | None
    chapter_id: int | None
    scene_id: int | None


Recorder = Callable[[CallRecord], None]


@dataclass(frozen=True)
class BadReply:
    """A reply the app could not use, kept so that somebody can see what the model did."""

    purpose: str
    provider: str
    model: str
    problem: str
    reply: str
    chapter_id: int | None
    scene_id: int | None


# (chapter, scene) this thread's calls are for: passing them through every request would touch
# each caller for something only the log needs.
_place: ContextVar[tuple[int | None, int | None]] = ContextVar("llm_place", default=(None, None))


@contextlib.contextmanager
def call_place(chapter_id: int | None, scene_id: int | None = None) -> Iterator[None]:
    """Record the calls made inside as belonging to this chapter and scene."""
    token = _place.set((chapter_id, scene_id))
    try:
        yield
    finally:
        _place.reset(token)


@dataclass(frozen=True)
class Retrying:
    """A call failed and will be tried again: what a progress line can tell the user."""

    attempt: int  # the attempt that failed, from 1
    attempts: int  # attempts this call gets in all
    wait_s: float
    lost: bool  # the server could not be reached at all (vs. busy, throttling or slow)


# Called before each wait, and with None once a retried call got through.
OnRetry = Callable[[Retrying | None], None]


@dataclass
class RetryPolicy:
    attempts: int = 6
    base_delay: float = 2.0
    max_delay: float = 90.0
    # A runner that never reached its server (no network when the run starts) gives up after a
    # few seconds instead of the whole backoff, which sat silent for ~40 s (trial report
    # 2026-12-18). Once one call got through, a lost connection is a blip in a long run and
    # gets the full backoff; a slow or busy server always does.
    unreached_attempts: int = 3
    unreached_delay: float = 1.0
    sleep: Callable[[float], None] | None = None  # None: a wait that a stop ends
    rng: random.Random = field(default_factory=random.Random)

    def delay(self, attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return min(retry_after, self.max_delay)
        # Full jitter keeps parallel chapter workers from retrying in lockstep.
        return self.rng.uniform(0, min(self.max_delay, self.base_delay * 2**attempt))

    def unreached_wait(self, attempt: int) -> float:
        # Short and growing (≈1 s, 2 s); half jitter so parallel workers still spread out.
        return self.unreached_delay * (attempt + 1) * self.rng.uniform(0.5, 1.0)


class LLMRunner:
    """A provider + model choice with retries, a budget and a usage recorder."""

    def __init__(
        self,
        provider: Provider,
        *,
        budget: Budget | None = None,
        retry: RetryPolicy | None = None,
        recorder: Recorder | None = None,
        on_retry: OnRetry | None = None,
        fetched_prices: ExtraPrices = None,
        on_bad_reply: Callable[[BadReply], None] | None = None,
        purpose_prefix: str = "",
        thinking: Thinking | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        # The effort of this model, whatever the request says: the models of one route each
        # have their own. None: as the request says.
        self.thinking = thinking
        # "compare.": calls of a model comparison count apart from the volume's translation.
        self.purpose_prefix = purpose_prefix
        self.provider = provider
        self.budget = budget or Budget(None)
        self.retry = retry or RetryPolicy()
        self.recorder = recorder
        self.on_bad_reply = on_bad_reply
        self.on_retry = on_retry
        # Set by the first answer from the server (any answer, even an error status): from then
        # on a lost connection is retried with the full backoff. Parallel workers share it.
        self.reached = False
        # Set when a call gave up without ever reaching the server: the next calls (other
        # scenes or chapters) try once instead of waiting through the same retries again.
        self.offline = False
        # Profiles of OpenAI-compatible providers carry user-declared prices (config.toml).
        self.prices = getattr(provider, "prices", None)
        # Prices advertised by the provider's GET /models cache (below config.toml overrides).
        self.fetched_prices = fetched_prices
        # Off-peak discounts only on the vendor's own API (a mock or test provider: not known).
        profile = getattr(provider, "profile", None)
        self.vendor = vendor_of(profile) if isinstance(profile, ProviderProfile) else None
        self._warned_unpriced: set[str] = set()
        # Two strengths of a stop. The job's Stop (``cancel``) ends the waits and sends no retry,
        # but a new request still goes out: the scene at work is finished. stop_calls() (Ctrl-C)
        # sends nothing more at all.
        self._cancel = cancel or threading.Event()
        self._stopped = threading.Event()
        # Workers beyond what the provider runs at once queue here, where stop_calls() reaches
        # them, not inside the adapter, which would still send each of them after a Ctrl-C.
        limit = profile.parallel_limit() if isinstance(profile, ProviderProfile) else None
        self._slots = threading.BoundedSemaphore(limit) if limit else None

    def stop_calls(self) -> None:
        """Send nothing more from this runner, retries included; calls in flight finish."""
        self._stopped.set()
        self._cancel.set()  # ends the waits before a retry

    def keep_bad_reply(self, purpose: str, model: str, problem: str, reply: str) -> None:
        """Keep a reply the caller could not use, for the call it was just answered by."""
        if self.on_bad_reply is None or not reply.strip():
            return
        chapter_id, scene_id = _place.get()
        # A lone surrogate (a JSON "\ud83d" cut in half) is not storable text.
        text = reply.encode("utf-8", "replace").decode("utf-8")
        purpose = self.purpose_prefix + purpose
        try:
            self.on_bad_reply(
                BadReply(
                    purpose, self.provider.name, model, mask(problem), text, chapter_id, scene_id
                )
            )
        except Exception as exc:  # a note for later must never cost lines already paid for
            logger.warning("không lưu được câu trả lời hỏng: %s", type(exc).__name__)

    def _check_priced(self, model: str) -> None:
        if (
            model in self._warned_unpriced
            or self.budget.limit_usd is None
            or self.provider.name in {"echo", "mock"}
            # Plan quota, not money: the budget has nothing to count.
            or getattr(self.provider, "subscription", False)
            or price_for(
                model,
                extra=self.prices,
                vendor=self.vendor,
                fetched=self.fetched_prices,
            )
            is not None
        ):
            return
        self._warned_unpriced.add(model)
        logger.warning(
            "%s:%s không có giá trước: sẽ dùng usage.cost nếu nhà cung cấp trả về, "
            "và hạn mức %.2f USD chỉ chặn được khi biết chi phí thực; "
            "nên giữ giới hạn chi tiêu ở phía nhà cung cấp.",
            self.provider.name,
            model,
            self.budget.limit_usd,
        )

    def complete(self, request: LLMRequest, *, purpose: str) -> LLMResult:
        self._check_priced(request.model)
        if self.thinking is not None:
            request = request.model_copy(update={"thinking": self.thinking})
        chars = sum(len(m.content) for m in request.messages)
        reserved = self.budget.reserve(
            estimate_cost(
                request.model,
                chars // 3,
                request.max_output_tokens or chars // 3,
                self.prices,
                self.vendor,
                fetched=self.fetched_prices,
            )
        )
        request = self._fit_caps(request)
        spent = 0.0
        try:
            result, attempts = self._attempts(request, purpose)
            spent = cost_usd(
                request.model,
                result.usage,
                extra=self.prices,
                vendor=self.vendor,
                fetched=self.fetched_prices,
            )
        except (TruncatedError, RefusalError) as exc:
            # Billed although unusable: count it so the budget sees the real spend.
            if exc.usage is not None:
                spent = cost_usd(
                    request.model,
                    exc.usage,
                    extra=self.prices,
                    vendor=self.vendor,
                    fetched=self.fetched_prices,
                )
            raise
        finally:
            self.budget.settle(reserved, spent)
        self._record(purpose, request.model, result, spent, attempts)
        return result

    def _fit_caps(self, request: LLMRequest) -> LLMRequest:
        """Drop parameters the model rejects (some refuse temperature/max_output_tokens)."""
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

    def _attempts(self, request: LLMRequest, purpose: str) -> tuple[LLMResult, int]:
        """The answer and how many tries it took."""
        last: LLMError | None = None
        started = time.monotonic()
        attempt = 0
        retried = False
        while True:
            try:
                with self._slots or contextlib.nullcontext():
                    if self._stopped.is_set() or (attempt and self._cancel.is_set()):
                        if retried:
                            self._notify(None)
                        raise Cancelled
                    result = self.provider.complete(request)
            except (RateLimitError, TransientError) as exc:
                last = exc
                lost = isinstance(exc, ConnectionLostError)
                if not lost:
                    self.reached = True  # throttled, busy or slow: the server is there
                unreached = lost and not self.reached
                if unreached:
                    # Never more than the policy allows: attempts=1 turns retries off.
                    limit = (
                        1
                        if self.offline
                        else min(self.retry.unreached_attempts, self.retry.attempts)
                    )
                elif isinstance(exc, NoModelCallError):
                    limit = min(2, self.retry.attempts)
                else:
                    limit = self.retry.attempts
                if attempt + 1 >= limit:
                    if unreached:
                        self.offline = True
                    if retried:
                        self._notify(None)  # no "trying again" line left over a call that gave up
                    break  # out of attempts: report now instead of waiting for nothing
                wait = (
                    self.retry.unreached_wait(attempt)
                    if unreached
                    else self.retry.delay(
                        attempt, exc.retry_after if isinstance(exc, RateLimitError) else None
                    )
                )
                logger.warning(
                    "%s:%s %s: %s, thử lại lần %d/%d sau %.1f giây (%s)",
                    self.provider.name,
                    request.model,
                    purpose,
                    "không kết nối được" if lost else "máy chủ bận hoặc trả lời chậm",
                    attempt + 2,
                    limit,
                    wait,
                    mask(str(exc)),
                )
                self._notify(Retrying(attempt + 1, limit, wait, lost))
                retried = True
                if self.retry.sleep is None:
                    self._cancel.wait(wait)
                else:
                    self.retry.sleep(wait)
                attempt += 1
                continue
            except (TruncatedError, RefusalError) as exc:
                self.reached = True
                if retried:
                    self._notify(None)
                usage = exc.usage
                partial = (
                    LLMResult(
                        provider=self.provider.name, model=request.model, text="", usage=usage
                    )
                    if usage is not None
                    else None
                )
                cost = (
                    cost_usd(
                        request.model,
                        usage,
                        extra=self.prices,
                        vendor=self.vendor,
                        fetched=self.fetched_prices,
                    )
                    if usage
                    else 0.0
                )
                self._record(purpose, request.model, partial, cost, attempt + 1, started, exc)
                raise
            except LLMError as exc:
                if isinstance(exc, ProviderError) and not isinstance(exc, NetworkDownError):
                    self.reached = True  # the server answered, if only with an error status
                if retried:
                    self._notify(None)
                self._record(purpose, request.model, None, 0.0, attempt + 1, started, exc)
                raise
            self.reached = True
            self.offline = False
            if retried:
                self._notify(None)
            return result, attempt + 1
        assert last is not None
        self._record(purpose, request.model, None, 0.0, attempt + 1, started, last)
        raise last

    def _notify(self, retrying: Retrying | None) -> None:
        if self.on_retry is None:
            return
        try:
            self.on_retry(retrying)
        except Exception:  # a progress line must never turn a retry into a failure
            logger.exception("không cập nhật được dòng tiến độ khi thử lại")

    def _record(
        self,
        purpose: str,
        model: str,
        result: LLMResult | None,
        cost: float,
        attempts: int,
        started: float = 0.0,
        error: LLMError | None = None,
    ) -> None:
        if isinstance(error, TruncatedError):
            self.keep_bad_reply(purpose, model, str(error), error.partial_text)
        purpose = self.purpose_prefix + purpose
        if error is not None:
            error.call = FailedCall(self.provider.name, model, purpose, attempts)
        if self.recorder is None:
            return
        chapter_id, scene_id = _place.get()
        found = code_of(error) if error is not None else None
        self.recorder(
            CallRecord(
                purpose=purpose,
                provider=self.provider.name,
                model=model,
                result=result,
                cost_usd=cost,
                attempts=attempts,
                # A failed call has no latency of its own: how long the user waited for nothing.
                latency_ms=result.latency_ms
                if result is not None and error is None
                else int((time.monotonic() - started) * 1000),
                error=type(error).__name__ if error is not None else None,
                error_code=(found[0] if found else llm_error_code(error))
                if error is not None
                else None,
                error_detail=mask(str(error))[:DETAIL_MAX] if error is not None else None,
                chapter_id=chapter_id,
                scene_id=scene_id,
            )
        )
