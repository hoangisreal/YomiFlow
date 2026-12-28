"""What every paid step shares: progress, call log, budget, retry notice, off-peak wait."""

from __future__ import annotations

import sqlite3
import threading
import weakref
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from yomiflow.engines.translate import dryrun
from yomiflow.infra.llm.base import make_provider
from yomiflow.infra.llm.errors import LocalServerDownError
from yomiflow.infra.llm.price_cache import cached_prices_for, cached_reasoning_for
from yomiflow.infra.llm.pricing import Budget, has_offpeak, seconds_until_offpeak
from yomiflow.infra.llm.profiles import vendor_of
from yomiflow.infra.llm.runtime import BadReply, CallRecord, LLMRunner, OnRetry, Retrying
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.shared.errors import Cancelled, coded
from yomiflow.usecases.config import ModelChoice, Settings

Progress = Callable[[float, str], None]


def _free_refused[E: Exception](kind: type[E], choice: ModelChoice, step: str) -> E:
    """ADR-0008: no rate-limited free tier (``:free``) for paid steps."""
    return coded(
        kind(f"{choice}: không dùng model miễn phí (:free) cho {step}"),
        "free_model_refused",
        model=str(choice),
    )


class _Recorder:
    """Writes one ``llm_call`` row per call; shared by worker threads."""

    def __init__(self, db_path: Path, volume_id: int | None) -> None:
        self._conn = connect(db_path)
        # Runners are built per call and dropped; close the connection with the recorder.
        weakref.finalize(self, self._conn.close)
        self._lock = threading.Lock()
        self._volume_id = volume_id

    def __call__(self, call: CallRecord) -> None:
        u = call.result.usage if call.result else None
        with self._lock:
            repo.record_llm_call(
                self._conn,
                volume_id=self._volume_id,
                purpose=call.purpose,
                provider=call.provider,
                model=call.model,
                input_tokens=u.input_tokens if u else 0,
                output_tokens=u.output_tokens if u else 0,
                cache_hit_tokens=u.cache_hit_tokens if u else 0,
                cache_miss_tokens=u.cache_miss_tokens if u else 0,
                reasoning_tokens=u.reasoning_tokens if u else 0,
                cost_usd=call.cost_usd,
                latency_ms=call.latency_ms,
                error=call.error,
                error_code=call.error_code,
                error_detail=call.error_detail,
                attempts=call.attempts,
                chapter_id=call.chapter_id,
                scene_id=call.scene_id,
            )

    def bad_reply(self, bad: BadReply) -> None:
        with self._lock:
            repo.add_bad_reply(
                self._conn,
                volume_id=self._volume_id,
                purpose=bad.purpose,
                provider=bad.provider,
                model=bad.model,
                problem=bad.problem,
                reply=bad.reply,
                chapter_id=bad.chapter_id,
                scene_id=bad.scene_id,
            )


def volume_budget(conn: sqlite3.Connection, settings: Settings, volume_id: int) -> Budget:
    """The cap covers everything already spent on this volume, across runs.

    Every paid path builds its budget here, so this is also where an archived volume (replaced
    by a reimport) is refused before any money is spent on it.
    """
    repo.require_active(conn, volume_id, missing_ok=True)
    return Budget(settings.budget_usd, spent_usd=repo.volume_cost(conn, volume_id).cost_usd)


class RetryNotice:
    """Puts a waiting retry in a job's progress line, then the last real line back.

    Without it the app sat on "bắt đầu" for the whole backoff while the network was down
    (trial report 2026-12-18). Wrap the job's progress with :meth:`report` and pass the
    notice as a runner's ``on_retry``; parallel workers share it. In the pipeline the
    progress given here is the step's own report, which adds "2/5 Dịch: " itself.
    """

    def __init__(self, progress: Progress | None) -> None:
        self._progress = progress
        self._lock = threading.Lock()
        # What the line said before any report of this job: the pipeline's "bắt đầu".
        self._last: tuple[float, str] = (0.0, "bắt đầu")
        self._showing = False

    def report(self, frac: float, message: str) -> None:
        with self._lock:  # held while calling out: a stale line must never overwrite a newer
            self._last = (frac, message)
            self._showing = False
            if self._progress is not None:
                self._progress(frac, message)

    def __call__(self, retrying: Retrying | None) -> None:
        if self._progress is None:
            return
        with self._lock:
            frac, message = self._last
            if retrying is None:
                if not self._showing:
                    return
                self._showing = False
            else:
                self._showing = True
                # Fixed forms: the app translates them (desktop/app/src/lib/jobs/progress.ts).
                what = "mất kết nối tới model" if retrying.lost else "model bận"
                message = f"{what}, thử lại lần {retrying.attempt + 1}/{retrying.attempts}"
            self._progress(frac, message)


def make_runner(
    choice: ModelChoice,
    settings: Settings,
    volume_id: int | None,
    budget: Budget,
    on_retry: OnRetry | None = None,
    *,
    cancel: threading.Event | None,
    purpose_prefix: str = "",
    thinking: Thinking | None = None,
) -> LLMRunner:
    """``cancel``: the job's Stop, so that it also ends the waits before a retry; required, or a
    new step forgets it. ``thinking``: this model's own effort, over what the engine asks for."""
    from yomiflow.infra.llm.catalog import entry_for
    from yomiflow.infra.llm.connections import app_name, local_server_down

    profile = settings.providers.get(choice.provider)
    if profile is not None and local_server_down(profile):
        # A closed port would cost every scene the whole retry backoff (~40 s) and end in
        # "transient failure"; one loopback connect says what is wrong now.
        entry = entry_for(profile.name)
        app = app_name(entry.label) if entry else profile.name
        raise coded(
            LocalServerDownError(
                f"{app} chưa chạy ({profile.base_url}): mở {app} rồi chạy lại lệnh"
            ),
            "ai_not_running",
            app=app,
            models=str(choice),
        )
    recorder = _Recorder(settings.db_path, volume_id)
    return LLMRunner(
        make_provider(
            choice.provider,
            settings.providers,
            echo=dryrun.echo_reply,
            model_reasoning=cached_reasoning_for(settings.price_cache_file, choice.provider),
        ),
        budget=budget,
        recorder=recorder,
        on_bad_reply=recorder.bad_reply,
        purpose_prefix=purpose_prefix,
        on_retry=on_retry,
        fetched_prices=cached_prices_for(settings.price_cache_file, choice.provider),
        thinking=thinking,
        cancel=cancel,
    )


def _utcnow() -> datetime:
    return datetime.now(UTC)


def offpeak_gate(
    settings: Settings, cancel: threading.Event | None
) -> Callable[[str], None] | None:
    """Before-call hook that waits out DeepSeek's full-price hours; None when not asked.

    Naps are at most a minute and double as the stop check, so Stop is noticed quickly. Models
    of other providers have no half-price window and never wait.
    """
    if not settings.offpeak_only:
        return None
    stop = cancel or threading.Event()
    # A DeepSeek model through a gateway has no half-price window to wait for. The hook only
    # sees the model id: when map and reduce share one through different providers, wait if
    # either is DeepSeek's own API.
    vendors: dict[str, set[str | None]] = {}
    for c in (settings.prescan_map, settings.prescan_reduce):
        vendors.setdefault(c.model, set()).add(vendor_of(settings.providers.get(c.provider)))

    def gate(model: str) -> None:
        if not any(has_offpeak(model, v) for v in vendors.get(model, {None})):
            return
        while (wait := seconds_until_offpeak(_utcnow())) > 0:
            if stop.wait(min(wait, 60.0)):
                raise Cancelled

    return gate
