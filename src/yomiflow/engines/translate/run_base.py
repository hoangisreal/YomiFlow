"""What every Phase 2 mode shares: the model route, stop and off-peak waits, writing lines."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path

from yomiflow.content.bible.io import freeze, load_bible
from yomiflow.content.bible.model import (
    split_noun_bank,
)
from yomiflow.engines.lines import (
    LOST_NARRATION,
    LOST_SPEECH,
    check_line,
    lost_text,
    mend_line,
    translator_note_of,
    with_translator_note,
)
from yomiflow.engines.translate import prompt, rules
from yomiflow.engines.translate.parse import (
    SHORT,
    ParsedLine,
    length_problem,
    polish,
)
from yomiflow.engines.translate.state import (
    Ctx,
    Progress,
    RouteEntry,
    RouteState,
    RunStats,
    SwitchReason,
)
from yomiflow.infra.llm.errors import (
    AccountError,
    LLMError,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.pricing import has_offpeak, seconds_until_offpeak
from yomiflow.infra.llm.runtime import LLMRunner, OnRetry
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db, transaction
from yomiflow.infra.store.errors import HumanLockedError
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)


def own_problem(error: str, ordinal: int) -> str:
    """Line ``ordinal``'s part of a scene's joined ``[n] problem; [m] problem``; else ``error``."""
    own = re.search(rf"(?:^|; )(\[{ordinal}\] .*?)(?=; \[\d+\] |$)", error, re.DOTALL)
    return own.group(1) if own else error


class RunBase:
    """The state of one run and the steps every mode uses."""

    def __init__(
        self,
        db_path: Path,
        *,
        runner: LLMRunner,
        model: str,
        fallback: tuple[LLMRunner, str] | None = None,
        family: str = "",
        chain: Sequence[RouteEntry] = (),
        rescuers: Sequence[RouteEntry] = (),
        thinking: Thinking = "off",
        concurrency: int = 4,
        session_cap: int = 11_000,
        max_output_tokens: int = 16_000,
        temperature: float = 1.0,
        repair_rounds: int = 2,
        progress: Progress | None = None,
        cancel: threading.Event | None = None,
        offpeak_only: bool = False,
        dynamic_bible: bool = False,
        compact_tags: bool = False,
        now: Callable[[], datetime] | None = None,
        sleep: Callable[[float], bool] | None = None,
    ) -> None:
        self.offpeak_only = offpeak_only
        self.dynamic_bible = dynamic_bible
        self.compact_tags = compact_tags
        self._now = now or (lambda: datetime.now(UTC))
        self.db_path = db_path
        # Route = primary + the chain the user listed (ADR-0008). Each
        # scene pins one entry when it starts (thread-local), so a switch — an account error or
        # switch_route — takes effect at a scene boundary and never mixes models in one scene.
        self._route: list[RouteEntry] = [RouteEntry(runner, model, family), *chain]
        self._active = 0
        self._pending: list[RouteEntry] | None = None
        self._tls = threading.local()
        # Asked, after the route, for the lines that are still missing at the end of a run.
        self.rescuers = tuple(rescuers)
        # Refusal-only fallback (legacy [models] fallback): never used for account errors.
        self.fallback = fallback
        # (reason, model now active, route models) after a switch is applied; set by services.
        self.on_switch: Callable[[SwitchReason, str, list[str]], None] | None = None
        # The job's retry notice, for runners built later by a route switch; set by services.
        self.retry_notice: OnRetry | None = None
        self.thinking: Thinking = thinking
        self.concurrency = max(1, concurrency)
        self.session_cap = session_cap
        self.max_output_tokens = max_output_tokens
        # Per-part scene metadata stored on thread-local storage (never mutated across threads).
        self._tls.scene_pairs = {}
        self._tls.scene_meta = {}
        self._tls.scene_dynamic = {}
        self.temperature = temperature
        self.repair_rounds = repair_rounds
        self.progress = progress or (lambda _p, _m: None)
        self.cancel = cancel or threading.Event()
        # Event.wait returns True once the event is set, so a nap is also a stop check.
        self._sleep: Callable[[float], bool] = sleep or self.cancel.wait
        self._lock = threading.Lock()
        # Set on an account error (wrong key, no credit): other chapters stop at their next scene.
        self._abort = threading.Event()
        # Set by Ctrl-C: unlike Stop in the app, not even a running scene sends its next request.
        self._halt = threading.Event()
        # Session prefixes the primary model refused: the content filter rejects every later
        # request that still carries the same chapter text, so those go straight to fallback.
        self._rejected_prefixes: set[str] = set()
        # Breaker: a primary that fails in several sessions and never once succeeds is
        # misconfigured (Gemini answers a wrong key with 400), not filtering content.
        self._primary_failed: set[str] = set()
        self._primary_ok = False
        self._lost_scenes = 0  # scenes in a row that could not reach any model
        # Scenes since the active model's last usable answer that got no requested line from it.
        self._silent_scenes: set[int] = set()
        self._fallback_ids: set[int] = set()
        self._failed: dict[int, int] = {}  # line this run has no translation for → its scene
        # Chapters that lost a scene to an outage (not to a refusal): worth one more pass.
        self._outage_chapters: set[int] = set()
        self._stats = RunStats()
        self._done_scenes = 0
        self._total_scenes = 1
        # translate_volume counts replayed scenes as done (a resume); re-translation modes only
        # count the scenes they redo, otherwise progress passes 100%.
        self._count_replays = True
        # Replacement rules per volume, read once per job: an edit made mid-job applies to the
        # next job (or to existing text via rules.apply_rules_to_volume).
        self._rules: dict[int, list[rules.CompiledRule]] = {}

    # ------------------------------------------------------------------ model route
    def _pinned(self) -> tuple[int, list[RouteEntry]]:
        """(index, route) of this thread's scene, else the route's active entry."""
        route = getattr(self._tls, "route", None)
        if route is not None:
            return self._tls.index, route
        with self._lock:  # index and list must come from the same route
            return self._active, self._route

    @property
    def runner(self) -> LLMRunner:
        index, route = self._pinned()
        return route[index].runner

    @property
    def model(self) -> str:
        index, route = self._pinned()
        return route[index].model

    @model.setter
    def model(self, value: str) -> None:
        with self._lock:
            # A new list: scenes that pinned the old one keep their model to the end.
            route = list(self._route)
            entry = route[self._active]
            route[self._active] = RouteEntry(entry.runner, value, entry.family)
            self._route = route

    def _reset_breaker(self) -> None:
        """A new active model starts with a clean record (caller holds ``_lock``): the
        breaker must still catch a misconfigured model reached by a switch."""
        self._primary_ok = False
        self._primary_failed.clear()
        self._silent_scenes.clear()

    @property
    def pending_switch(self) -> bool:
        return self._pending is not None

    def route_state(self) -> RouteState:
        """Models of the route, the active one and a queued user switch (for the UI)."""
        with self._lock:
            return RouteState(
                models=[e.label for e in self._route],
                active=self._active,
                pending=None if self._pending is None else [e.label for e in self._pending],
                budget=self._route[0].runner.budget,
            )

    def _notify_switch(self, reason: SwitchReason, route: list[RouteEntry], active: int) -> None:
        # Called outside the lock (the callback writes to the DB) with the route captured
        # inside it, so a concurrent switch cannot relabel this event.
        if self.on_switch is not None:
            labels = [e.label for e in route]
            try:
                self.on_switch(reason, labels[active], labels)
            except Exception:  # a failed notice must not fail the scene
                logger.exception("không báo được việc đổi tuyến model")

    def switch_route(self, entries: Sequence[RouteEntry]) -> None:
        """Change models without stopping the job: applies from the next scene on; that
        scene's session history is replayed to the new model (one cache miss)."""
        if not entries:
            raise ValueError("tuyến cần ít nhất một model")
        with self._lock:
            self._pending = list(entries)

    def _begin_scene(self) -> None:
        switched = False
        with self._lock:
            if self._pending is not None:
                self._route, self._active, self._pending = self._pending, 0, None
                self._reset_breaker()
                switched = True
                logger.warning("người dùng đã đổi tuyến model: giờ dùng %s", self._route[0].model)
            self._tls.route, self._tls.index = self._route, self._active
        if switched:
            self._notify_switch("user", self._tls.route, 0)

    def _end_scenes(self) -> None:
        self._tls.route = None

    def _switch_after(self, index: int, route: list[RouteEntry], exc: AccountError) -> bool:
        """Move the job past the failing entry; False when the route has nothing left."""
        with self._lock:
            if route is not self._route or self._active != index or self._pending is not None:
                # Another chapter or the user already moved on (or queued a route): retry.
                return True
            if index + 1 >= len(route):
                return False
            self._active = index + 1
            self._reset_breaker()
            self._stats.model_switches += 1
            nxt = route[self._active].model
        logger.warning(
            "%s: %s; chuyển sang %s cho phần còn lại của việc", route[index].model, exc, nxt
        )
        self._notify_switch("account_error", route, index + 1)
        return True

    def _chapters_of(self, volume_id: int) -> list[repo.ChapterRow]:
        with open_db(self.db_path) as conn:
            return repo.list_chapters(conn, volume_id)

    def _await_offpeak(self, entry: RouteEntry | None = None) -> None:
        """Pause between scenes while DeepSeek charges full price (opt-in).

        Naps are at most a minute so Stop is noticed quickly; a scene already running finishes.
        Only DeepSeek's own API has a half-price window, so other models never wait.
        ``entry``: the model about to be asked, when it is not the route's current one.
        """
        model = self.model if entry is None else entry.model
        vendor = (self.runner if entry is None else entry.runner).vendor
        if not self.offpeak_only or not has_offpeak(model, vendor):
            return
        while (wait := seconds_until_offpeak(self._now())) > 0:
            # The app translates this form (desktop/app/src/lib/jobs/progress.ts).
            self.progress(0.0, f"chờ giờ thấp điểm DeepSeek (~{int(wait // 60)} phút)")
            if self._sleep(min(wait, 60.0)) or self._abort.is_set():
                raise Cancelled

    # ------------------------------------------------------------------ shared steps
    def _conn(self) -> sqlite3.Connection:
        return connect(self.db_path)

    def _context(
        self, conn: sqlite3.Connection, volume_id: int, *, force: frozenset[int], use_cache: bool
    ) -> Ctx:
        volume = repo.get_volume(conn, volume_id)
        if self.runner.provider.name != repo.DRY_RUN_MODEL:
            # Every job starts here: none may resume, replay or refine a --dry-run's echo.
            repo.discard_dry_run(conn, volume_id=volume_id)
        bible = load_bible(conn, volume.series_id)
        digest = freeze(conn, volume.series_id, bible)
        lang = volume.source_lang
        noun_bank = split_noun_bank(bible) if self.dynamic_bible else None
        sys_text = prompt.system_prompt(
            bible, lang, noun_bank=noun_bank, compact_tags=self.compact_tags
        )
        return Ctx(
            volume,
            bible,
            digest,
            sys_text,
            force,
            use_cache,
            lang,
            noun_bank=noun_bank,
        )

    def _run_pool[T](self, work: Callable[[T], None], items: Sequence[T]) -> None:
        """Run ``work`` over ``items`` in parallel; Ctrl-C stops the paid calls at once."""
        idle = threading.Condition()
        busy = 0

        def tracked(item: T) -> None:
            nonlocal busy
            with idle:
                busy += 1
            try:
                work(item)
            finally:
                with idle:
                    busy -= 1
                    idle.notify_all()

        with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
            try:
                futures = [pool.submit(tracked, item) for item in items]
                # Short waits: Windows delivers Ctrl-C to the main thread only between them.
                while wait(futures, timeout=0.5).not_done:
                    pass
            except KeyboardInterrupt:
                self._halt_calls()
                pool.shutdown(wait=False, cancel_futures=True)
                # Wait for the calls in flight, whose text is saved. Leaving the pool is not
                # enough: it forgets a thread that Ctrl-C caught while it was being started.
                with idle:
                    while busy:
                        idle.wait(0.5)
                raise
        for future in futures:
            future.result()

    def _halt_calls(self) -> None:
        self._halt.set()
        self.cancel.set()
        with self._lock:
            runners = [entry.runner for entry in self._route]
        if self.fallback is not None:
            runners.append(self.fallback[0])
        for runner in runners:
            runner.stop_calls()
        logger.warning(
            "đang dừng ngay: không gọi model thêm lần nào, chỉ chờ lưu các câu trả lời đang về"
        )

    def _finish_volume(self, conn: sqlite3.Connection, volume_id: int) -> None:
        segs = repo.list_segments(conn, volume_id=volume_id)
        done = repo.settled(repo.get_translations(conn, [s.id for s in segs]))
        repo.set_volume_status(
            conn, volume_id, "translated" if len(done) == len(segs) else "translating"
        )
        repo.add_event(
            conn, volume_id=volume_id, kind="translate.done", payload=self._stats.model_dump()
        )

    def _is_active(self, index: int, route: list[RouteEntry]) -> bool:
        """Caller holds ``_lock``: is this pinned entry still the job's active model?"""
        return route is self._route and index == self._active

    @staticmethod
    def _accept(
        parsed: dict[int, ParsedLine],
        wanted: dict[int, repo.SegmentRow],
        accepted: dict[int, ParsedLine],
        short: dict[int, ParsedLine],
        batch: dict[int, repo.SegmentRow],
        *,
        lang: str = "en",
    ) -> dict[int, str]:
        """Accept valid lines of ``wanted``; return the problems to repair.

        ``short`` keeps the latest valid-but-short line per ordinal, so a worse repair reply
        cannot throw away a usable translation. A merge is only suspected when the directly
        following segment of the batch is requested and missing from this reply.
        """
        problems: dict[int, str] = {}
        for ordinal, seg in sorted(wanted.items()):
            line = parsed.get(ordinal)
            if line is None:
                problems[ordinal] = "thiếu đoạn này"
                continue
            issue = check_line(seg.source_text, line.text)
            if issue and (mended := mend_line(seg.source_text, line.text)) is not None:
                line.text, issue = mended, None
            if issue is None:
                nxt = batch.get(ordinal + 1)
                lost = None
                if nxt is not None and nxt.ordinal in wanted and nxt.ordinal not in parsed:
                    lost = nxt.source_text
                issue = length_problem(
                    seg.source_text, line.text, missing_next=lost, lang=lang
                ) or lost_text(seg.source_text, line.text, lang=lang)
            if issue is None:
                accepted[ordinal] = line
            else:
                problems[ordinal] = issue
                if issue in (SHORT, LOST_SPEECH, LOST_NARRATION):
                    short[ordinal] = line
        return problems

    def _complete(
        self, runner: LLMRunner, model: str, messages: list[Message], purpose: str
    ) -> str:
        if self._halt.is_set():
            raise Cancelled
        try:
            result = runner.complete(
                LLMRequest(
                    model=model,
                    messages=tuple(messages),
                    thinking=self.thinking,
                    max_output_tokens=self.max_output_tokens,
                    temperature=self.temperature,
                ),
                purpose=purpose,
            )
        except LLMError:
            if self._halt.is_set():  # stopped, not failed: no fallback, no line marked as failed
                raise Cancelled from None
            raise
        return result.text

    def _rules_for(self, conn: sqlite3.Connection, volume_id: int) -> list[rules.CompiledRule]:
        with self._lock:
            cached = self._rules.get(volume_id)
        if cached is None:
            cached = rules.compile_rules(rules.rules_for_volume(conn, volume_id))
            with self._lock:
                self._rules.setdefault(volume_id, cached)
        return cached

    def _write(
        self,
        conn: sqlite3.Connection,
        seg: repo.SegmentRow,
        text: str,
        origin: str,
        notes: str,
        key: str,
        flag: str | None,
        model: str | None = None,
        *,
        fixing: bool = False,
    ) -> None:
        """``fixing``: the line's text changes, its translator's note does not (ADR-0019), so the
        note stored now is kept: the user may have written it while the model answered."""
        # NFC before the rules: rule patterns are stored precomposed, and a model may answer with
        # combining marks that would otherwise never match.
        raw = repo.nfc(polish(seg.source_text, text))
        text, _used = rules.apply_rules(seg.source_text, raw, self._rules_for(conn, seg.volume_id))
        try:
            with transaction(conn):  # the note is read and written under one lock
                if fixing and (now := repo.get_translations(conn, [seg.id]).get(seg.id)):
                    notes = with_translator_note(notes, seg.ordinal, translator_note_of(now.notes))
                    if now.flag == repo.RESTART_FLAG:  # mended old text is still old text
                        flag = now.flag
                wrote = repo.write_machine_translation(
                    conn,
                    segment_id=seg.id,
                    text=text,
                    origin=origin,
                    model=model or self.model,
                    cache_key=key,
                    notes=notes,
                    flag=flag,
                    raw_text=raw,
                )
        except HumanLockedError:
            # The user locked it while we were translating: their text wins, ours is dropped.
            logger.info("segment %d was locked during translation; skipped", seg.id)
            self._not_failed(seg.id)
            return
        if not wrote:
            logger.info("segment %d keeps its real translation over the dry run's echo", seg.id)
            return
        self._not_failed(seg.id)
        if origin != "cache":
            with self._lock:
                self._stats.segments_written += 1

    def _not_failed(self, seg_id: int) -> None:
        """A line counted as failed has a text after all: a later try's, or the user's own."""
        with self._lock:
            if self._failed.pop(seg_id, None) is not None:
                self._stats.segments_failed -= 1

    def _fail(
        self,
        conn: sqlite3.Connection,
        segs: list[repo.SegmentRow],
        keys: dict[int, str],
        error: str,
    ) -> None:
        repo.flag_stale(conn, segment_ids=[s.id for s in segs])
        with transaction(conn):
            for s in segs:
                repo.record_attempt(
                    conn,
                    segment_id=s.id,
                    text="",
                    origin="llm",
                    model=self.model,
                    cache_key=keys.get(s.id),
                    valid=False,
                    # Its own reason, not the scene's; a vendor reply may quote the key.
                    error=redact(own_problem(error, s.ordinal))[:500],
                )
        with self._lock:
            for s in segs:
                if s.id not in self._failed:  # a line that fails again is still one line
                    self._failed[s.id] = s.scene_id
                    self._stats.segments_failed += 1

    def _tick(self, *, reused: bool) -> None:
        with self._lock:
            if reused:
                self._stats.scenes_reused += 1
                if not self._count_replays:
                    return
            self._done_scenes += 1
            done, total = self._done_scenes, self._total_scenes
        # The app translates this form (desktop/app/src/lib/jobs/progress.ts).
        self.progress(min(done / total, 1.0), f"cảnh {done}/{total}")
