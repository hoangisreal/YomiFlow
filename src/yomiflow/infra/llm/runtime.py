"""Retry with backoff + metering around a provider.

This is the only place that retries: SDK clients are built with their own retries off.
"""

from __future__ import annotations

import atexit
import contextlib
import logging
import random
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import partial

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
    UnansweredError,
    llm_error_code,
)
from yomiflow.infra.llm.gate import AdaptiveGate, shared_gate
from yomiflow.infra.llm.pricing import Budget, ExtraPrices, cost_usd, estimate_cost, price_for
from yomiflow.infra.llm.profiles import ProviderProfile, vendor_of
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Thinking, Usage
from yomiflow.infra.llm.vendor_text import mask
from yomiflow.shared.errors import Cancelled, code_of

logger = logging.getLogger(__name__)

DETAIL_MAX = 500  # of an error's text, per recorded call
QUEUE_POLL_S = 0.2  # how often a call queued for its turn looks whether the job was stopped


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


@dataclass
class _Place:
    """The piece of work this thread's calls are for."""

    chapter_id: int | None = None
    scene_id: int | None = None
    paid: bool = False  # it has an answer already, which a stop must not throw away
    failed: bool = False  # its last call failed: the next one, on another model too, is a retry


# Passing it through every request would touch each caller for something only the runner needs.
_adaptive: ContextVar[AdaptiveGate | None] = ContextVar("llm_adaptive", default=None)
_place: ContextVar[_Place | None] = ContextVar("llm_place", default=None)


@contextlib.contextmanager
def call_place(chapter_id: int | None, scene_id: int | None = None) -> Iterator[None]:
    """The calls made inside are one piece of work, for this chapter and scene: a stop lets it
    finish once its first answer is paid for. Look at Stop yourself before you open one."""
    token = _place.set(_Place(chapter_id, scene_id))
    try:
        yield
    finally:
        _place.reset(token)


# Calls sent and not answered yet, each with what writes it down should the program end first.
_unanswered: dict[object, Callable[[], None]] = {}
_unanswered_lock = threading.Lock()


@contextlib.contextmanager
def _awaited(write_down: Callable[[], None]) -> Iterator[None]:
    key = object()
    with _unanswered_lock:
        _unanswered[key] = write_down
    try:
        yield
    finally:
        with _unanswered_lock:
            counted = _unanswered.pop(key, None) is None
        if counted:  # the program is ending: its cost must not be counted a second time
            raise Cancelled


def record_unanswered() -> None:
    """The program ends now: give every call still waiting for its answer a row with an estimated
    cost. The vendor bills it, and the budget of the next run must know."""
    with _unanswered_lock:
        left = list(_unanswered.values())
        _unanswered.clear()
    for write_down in left:
        try:
            write_down()
        except Exception:  # the others still have theirs to write
            logger.exception("không ghi được chi phí của một lượt gọi đang chờ")


# Runs once the worker threads are done: only calls made on a daemon thread are still left then.
atexit.register(record_unanswered)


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


class StopSignal(threading.Event):
    """A job's Stop that can also be a strong one: the program is ending, and an answer that is
    not stored within seconds is lost, so nothing more is asked for, as after a Ctrl-C."""

    at_once = False
    resumable = False  # only checkpointed jobs have an outer wait loop

    def set_at_once(self) -> None:
        self.at_once = True
        self.set()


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
        # Plan quota, not money: the budget has nothing to count, whatever the API's price for a
        # model of the same name.
        self._plan = bool(getattr(provider, "subscription", False))
        # Two strengths of a stop. The job's Stop (``cancel``) ends the waits, sends no retry and
        # begins no scene that queued for its turn, but the scene at work is finished (call_place).
        # stop_calls() (Ctrl-C) and a closing program (StopSignal) send nothing more at all.
        self._cancel = cancel or threading.Event()
        self._stopped = threading.Event()
        self._slots = (
            shared_gate(profile.name, profile.parallel_limit())
            if isinstance(profile, ProviderProfile)
            else None
        )
        # Why a call could not be written down (a full disk): no more are sent, for nobody would
        # know what they cost.
        self._unrecorded: BaseException | None = None

    def stop_calls(self) -> None:
        """Send nothing more from this runner, retries included; calls in flight finish."""
        self._stopped.set()
        self._cancel.set()  # ends the waits before a retry

    def _halted(self) -> bool:
        """The strong stop."""
        cancel = self._cancel
        return self._stopped.is_set() or (isinstance(cancel, StopSignal) and cancel.at_once)

    def keep_bad_reply(self, purpose: str, model: str, problem: str, reply: str) -> None:
        """Keep a reply the caller could not use, for the call it was just answered by."""
        if self.on_bad_reply is None or not reply.strip():
            return
        place = _place.get() or _Place()
        # A lone surrogate (a JSON "\ud83d" cut in half) is not storable text.
        text = reply.encode("utf-8", "replace").decode("utf-8")
        purpose = self.purpose_prefix + purpose
        try:
            self.on_bad_reply(
                BadReply(
                    purpose,
                    self.provider.name,
                    model,
                    mask(problem),
                    text,
                    place.chapter_id,
                    place.scene_id,
                )
            )
        except Exception as exc:  # a note for later must never cost lines already paid for
            logger.warning("không lưu được câu trả lời hỏng: %s", type(exc).__name__)

    def _check_priced(self, model: str) -> None:
        if (
            model in self._warned_unpriced
            or self.budget.limit_usd is None
            or self.provider.name in {"echo", "mock"}
            or self._plan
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

    def complete(
        self, request: LLMRequest, *, purpose: str, gate: AdaptiveGate | None = None
    ) -> LLMResult:
        self._check_priced(request.model)
        if self.thinking is not None:
            request = request.model_copy(update={"thinking": self.thinking})
        chars = sum(len(m.content) for m in request.messages)
        worst = estimate_cost(
            request.model,
            chars // 3,
            request.max_output_tokens or chars // 3,
            self.prices,
            self.vendor,
            fetched=self.fetched_prices,
        )
        reserved = self.budget.reserve(0.0 if self._plan else worst, self._stopped_waiting)
        request = self._fit_caps(request)
        spent, answered = 0.0, False
        try:
            with _adaptive.set(gate):
                result, attempts = self._attempts(request, purpose, reserved)
            spent = self._cost(request.model, result.usage)
            answered = True
        except LLMError as exc:
            # Billed although unusable: count it so the budget sees the real spend.
            spent = self._cost(request.model, exc.usage)
            answered = exc.usage is not None
            raise
        finally:
            self.budget.settle(reserved, spent)
            if (place := _place.get()) is not None:
                place.paid = place.paid or answered
                place.failed = not answered
        self._record(purpose, request.model, result, spent, attempts)
        return result

    def _cost(self, model: str, usage: Usage | None) -> float:
        if usage is None or self._plan:
            return 0.0
        return cost_usd(
            model, usage, extra=self.prices, vendor=self.vendor, fetched=self.fetched_prices
        )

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

    def _stopped_waiting(self) -> bool:
        """Whether a stop ends the wait of a call not sent yet. One for the next answer of work
        already paid for only heeds the strong stop: without it the lines are stored for good
        without their notes."""
        place = _place.get()
        at_work = place is not None and place.paid
        return self._halted() if at_work else self._cancel.is_set()

    @contextlib.contextmanager
    def _turn(self, *, retry: bool) -> Iterator[None]:
        """One of the calls the provider runs at once; ``Cancelled`` instead when a stop came
        first."""
        stopped = self._cancel.is_set if retry else self._stopped_waiting
        place = _place.get()
        waited = retry or (place is not None and place.failed)
        held = self._slots is None or self._slots.acquire(blocking=False)
        while self._slots is not None and not held:
            waited = True
            if stopped():
                raise Cancelled
            held = self._slots.acquire(timeout=QUEUE_POLL_S)
        try:
            if self._halted() or (waited and stopped()):
                raise Cancelled
            if self._unrecorded is not None:
                raise self._unrecorded
            yield
        finally:
            if self._slots is not None:
                self._slots.release()

    def _attempts(
        self, request: LLMRequest, purpose: str, reserved: float
    ) -> tuple[LLMResult, int]:
        """The answer and how many tries it took. ``reserved`` is held for the one at work."""
        last: LLMError | None = None
        started = time.monotonic()
        attempt = 0
        retried = False
        while True:
            try:
                write_down = partial(
                    copy_context().run,  # the chapter and scene of this thread
                    self._record_unanswered,
                    purpose,
                    request,
                    attempt + 1,
                    time.monotonic(),
                )
                stopped = self._cancel.is_set if attempt else self._stopped_waiting
                gate = _adaptive.get()
                slot = gate.turn(stopped) if gate else contextlib.nullcontext()
                with slot, self._turn(retry=attempt > 0), _awaited(write_down):
                    result = self.provider.complete(request)
            except Cancelled:
                if retried:
                    self._notify(None)
                raise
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
                if exc.usage is not None:  # the last try's cost is settled by complete()
                    self.budget.charge(self._cost(request.model, exc.usage))
                    self._record_failed(purpose, request.model, exc, attempt + 1, started)
                    if retried:
                        self._notify(None)
                    # No room left for another try: stop here.
                    self.budget.renew(reserved, self._cancel.is_set)
                self._notify(Retrying(attempt + 1, limit, wait, lost))
                retried = True
                if self.retry.sleep is None:
                    self._cancel.wait(wait)
                else:
                    self.retry.sleep(wait)
                attempt += 1
                continue
            except LLMError as exc:
                if isinstance(
                    exc, (ProviderError, TruncatedError, RefusalError)
                ) and not isinstance(exc, NetworkDownError):
                    self.reached = True  # the server answered, if only with an error status
                if retried:
                    self._notify(None)
                self._record_failed(purpose, request.model, exc, attempt + 1, started)
                raise
            self.reached = True
            self.offline = False
            if retried:
                self._notify(None)
            return result, attempt + 1
        assert last is not None
        self._record_failed(purpose, request.model, last, attempt + 1, started)
        raise last

    def _record_unanswered(
        self, purpose: str, request: LLMRequest, attempts: int, started: float
    ) -> None:
        # About as long as what was sent, up to its limit, and none of it cached.
        tokens = sum(len(m.content) for m in request.messages) // 3
        reply = min(tokens, request.max_output_tokens or tokens)
        cost = estimate_cost(
            request.model, tokens, reply, self.prices, self.vendor, fetched=self.fetched_prices
        )
        error = UnansweredError("app đóng khi model chưa trả lời xong; chi phí là ước tính")
        spent = 0.0 if self._plan else cost
        self._record(purpose, request.model, None, spent, attempts, started, error)

    def _record_failed(
        self, purpose: str, model: str, exc: LLMError, attempts: int, started: float
    ) -> None:
        reply = (
            LLMResult(provider=self.provider.name, model=model, text="", usage=exc.usage)
            if exc.usage is not None
            else None
        )
        self._record(purpose, model, reply, self._cost(model, exc.usage), attempts, started, exc)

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
        place = _place.get() or _Place()
        found = code_of(error) if error is not None else None
        try:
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
                    chapter_id=place.chapter_id,
                    scene_id=place.scene_id,
                )
            )
        except BaseException as exc:
            self._unrecorded = exc
            raise
