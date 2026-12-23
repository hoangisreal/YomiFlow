"""Phase 2 engine: per-chapter sessions, scene by scene, with checkpoints.

* A chapter is split into parts of at most ``session_cap`` source tokens; each part is one
  multi-turn session whose prefix (system + chapter message + ack) never changes.
* Each finished scene stores its clean turn in ``scene_turn``; a resumed or re-run session replays
  those turns as history instead of paying for them again. A turn is the bytes that were sent
  and is only replaced when the scene is translated again: fix, review and refine leave it, so
  the provider's prefix cache keeps serving the replay (ADR-0005).
* Chapters run in parallel threads, all reading one frozen bible snapshot.
* Every write goes through ``repo.write_machine_translation`` (the human-lock guard).
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from yomiflow.content.bible.io import freeze, load_bible
from yomiflow.content.bible.model import (
    Bible,
    Character,
    Edge,
    NounBank,
    render_dynamic_context,
    render_edges,
    split_noun_bank,
)
from yomiflow.engines.lines import (
    TranslatorNote,
    check_line,
    parse_notes,
    parse_translator_notes,
    translator_note_of,
    with_translator_note,
    without_translator_note,
)
from yomiflow.engines.qa import leftovers, line_checks, volume_checks
from yomiflow.engines.translate import prompt, rules
from yomiflow.engines.translate.parse import (
    SHORT,
    ParsedLine,
    length_problem,
    parse_output,
    parse_unresolved,
    polish,
    refine_problem,
)
from yomiflow.infra.llm.errors import (
    AccountError,
    BudgetExceededError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
    NetworkDownError,
    ProviderError,
    RateLimitError,
    RefusalError,
    RequestRejectedError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.pricing import Budget, has_offpeak, seconds_until_offpeak
from yomiflow.infra.llm.runtime import LLMRunner, OnRetry
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db, transaction
from yomiflow.infra.store.errors import HumanLockedError, is_disk_full
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

RefineMode = Literal["editor", "session"]
RefinePolicy = Literal["all", "flagged", "dialogue"]
FixMode = Literal["pronoun", "redo"]
STANDALONE_PRONOUN_FIX_LIMIT = 12
# One per "retranslate the affected scenes": the notebook digest and the scenes to redo.
BIBLE_REDO_EVENT = "bible.redo"
_ABORT_ERRORS = (FatalProviderError, BudgetExceededError, MissingAPIKeyError)
# A full disk or a broken database: no other reply could be saved either. Any other error (one
# chapter's odd text) stays with its chapter, or every rerun would stop the book at that point.
_SAVE_ERRORS = (sqlite3.Error, OSError)

Progress = Callable[[float, str], None]


class Cancelled(Exception):
    """Stopped by the user; every finished scene is checkpointed."""


class RunStats(BaseModel):
    scenes: int = 0
    scenes_reused: int = 0
    segments_written: int = 0
    segments_cached: int = 0
    segments_failed: int = 0
    segments_locked: int = 0
    fallback_scenes: int = 0
    model_switches: int = 0  # account errors that moved the job to the next model of the route
    # Lines asked for by id (retranslate-lines, job "segments") that were not sent: hand edits,
    # lines with no translation yet (translate them instead), ids of no line of the volume.
    skipped_locked: int = 0
    skipped_untranslated: int = 0
    skipped_missing: int = 0
    segments_sent: int = 0  # the lines that were sent (job "segments"), whatever came back
    # Refine/review: editor lines written vs refused by the guards (the draft is kept; refused
    # lines are also counted in segments_failed, as before).
    edits_accepted: int = 0
    edits_rejected: int = 0


@dataclass(frozen=True)
class RouteEntry:
    """One model of a translate route; ``family`` keeps refusals away from the same vendor."""

    runner: LLMRunner
    model: str
    family: str = ""

    @property
    def label(self) -> str:
        """``provider:model``, the form the user writes in config.toml and the API."""
        return f"{self.runner.provider.name}:{self.model}"


SwitchReason = Literal["user", "account_error"]


@dataclass(frozen=True)
class RouteState:
    models: list[str]  # provider:model
    active: int
    pending: list[str] | None
    budget: Budget  # the job's cap: models switched in must spend from the same one


@dataclass
class _Ctx:
    volume: repo.VolumeRow
    bible: Bible
    digest: str
    system: str
    force: frozenset[int]  # scene ids to re-translate even if a checkpoint exists
    use_cache: bool
    lang: str = "en"  # the volume's source language (ADR-0018)
    # Pronoun-fix mode: scene id → segment id → QA findings. Scenes are only replayed and
    # patched, never translated afresh.
    fix: dict[int, dict[int, list[str]]] | None = None
    fix_mode: FixMode = "pronoun"  # "redo": translate the lines again (selected by the user)
    # Session self-review (refine --mode session): scene id → segment id → QA hints, and the
    # checkpoint tag. Like ``fix``, scenes are only replayed, never translated afresh.
    review: dict[int, dict[int, list[str]]] | None = None
    review_tag: str = ""
    noun_bank: NounBank | None = None


# Measured on benchmark v0: Vietnamese output ≈ 2.37x source tokens (chars/4), plus "[n] "
# and the utterance notes. Batches stay under 80% of max_output_tokens to leave headroom.
OUTPUT_PER_SOURCE_TOKEN = 2.4
OUTPUT_BUDGET = 0.8
# Output tokens kept free for reasoning when thinking is on (measured 6-10k per scene at "low").
REASONING_RESERVE = {"low": 8_000, "high": 12_000}
MIN_BATCH_BUDGET = 2_000.0


# Japanese: Vietnamese runs ~3.2 characters per source character (ADR-0018), so a Japanese
# character costs about as much output as 3.2 English ones.
JA_SOURCE_CHAR_WEIGHT = 3.2


def estimate_source_tokens(source_text: str, lang: str = "en") -> int:
    from yomiflow.shared.source_lang import strip_ruby

    chars = (
        len(strip_ruby(source_text)) * JA_SOURCE_CHAR_WEIGHT if lang == "ja" else len(source_text)
    )
    return max(1, int(chars // 4))


def estimate_output_tokens(source_text: str, notes: int = 0, lang: str = "en") -> float:
    from yomiflow.shared.source_lang import strip_ruby

    if lang == "ja":
        # Furigana is shown to the model but not translated twice (matches parse/qa guards).
        chars = len(strip_ruby(source_text)) * JA_SOURCE_CHAR_WEIGHT
    else:
        chars = len(source_text)
    return OUTPUT_PER_SOURCE_TOKEN * chars / 4 + 4 + 8 * notes


def _without_tn(notes: str) -> str:
    return notes if translator_note_of(notes) is None else without_translator_note(notes)


def _draft_hash(conn: sqlite3.Connection, scene_id: int) -> str:
    """Digest of a scene's current translations (text, notes, lock) for refine checkpoints.

    Refine is keyed on the draft it last left behind, not on the bible digest: a glossary edit
    must not re-refine the whole volume, while a re-translated or hand-edited scene must.
    """
    segs = repo.list_segments(conn, scene_id=scene_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    # The translator's note is left out (only when there is one, so older checkpoints hold):
    # refine never touches it, and editing it by hand must not pay for a second refine.
    parts = [
        f"{s.id}\x1f{t.text}\x1f{_without_tn(t.notes)}\x1f{int(t.human_locked)}"
        if (t := trs.get(s.id))
        else ""
        for s in segs
    ]
    return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()[:24]


def _scene_answer(conn: sqlite3.Connection, segs: list[repo.SegmentRow]) -> str:
    """A scene as an assistant turn: ``[n] text notes`` per translated line, as the book has it.

    base_text, not text: the replayed answer is the model's own (pre-rules) text; replaying rule
    output would teach it the rewritten words, and the rules would then apply to them twice.
    """
    fresh = repo.get_translations(conn, [s.id for s in segs])
    return "\n".join(
        f"[{s.ordinal}] {t.base_text}" + (f" {t.notes}" if t.notes else "")
        for s in segs
        if (t := fresh.get(s.id)) is not None
    )


_ANSWER_LINE = re.compile(r"^\[(\d+)\] ", re.MULTILINE)
_TRAILING_NOTES = re.compile(r"(?:\s*⟦[^⟧]*⟧)+\s*$")


def _answer_lines(response: str) -> dict[int, str]:
    """Ordinal → text of a stored scene answer (the inverse of ``_scene_answer``, notes cut)."""
    marks = list(_ANSWER_LINE.finditer(response))
    out: dict[int, str] = {}
    for m, nxt in zip(marks, [*marks[1:], None], strict=True):
        body = response[m.end() : nxt.start() if nxt else len(response)].rstrip("\n")
        out[int(m.group(1))] = _TRAILING_NOTES.sub("", body)
    return out


def _refined_drafts(conn: sqlite3.Connection, volume_id: int, tag: str) -> set[tuple[int, str]]:
    """(scene id, draft hash) pairs a refine pass with ``tag`` already left behind."""
    return {
        (ev["scene_id"], ev["draft"])
        for ev in repo.list_events(conn, volume_id=volume_id, kind="refine.scene")
        if ev.get("tag") == tag
        and isinstance(ev.get("scene_id"), int)
        and isinstance(ev.get("draft"), str)
    }


def _merge_notes(old: str, line: ParsedLine) -> str:
    """The fixed line's notes, completed with stored ones for utterances it left out.

    Pronoun QA reads the notes; a reply that drops them would make the warning vanish without
    the pronoun being fixed. The stored translator's note is kept as it is: notes come from the
    translation pass only (ADR-0019), so a fix, review or refine reply neither adds, rewrites
    nor drops one.
    """
    have = {(n.segment, n.utterance) for n in line.notes}
    kept = [n for n in parse_notes(old) if (n.segment, n.utterance) not in have]
    merged = " ".join(n.render() for n in sorted([*line.notes, *kept], key=lambda n: n.utterance))
    stored = next(iter(parse_translator_notes(old).items()), None)
    if stored is None:
        return merged
    return f"{merged} {TranslatorNote(*stored).render()}".strip()


# Sessions in which the primary failed, with no success yet, before the run stops.
PRIMARY_BREAKER = 3
# Scenes in a row that could not reach the model at all (after retries) before the run pauses
# with "mất mạng" instead of failing every remaining scene.
NETWORK_DOWN_SCENES = 3


# Gemini 4 implicit cache recomputes the trailing 2,050 tokens when a new turn adds fewer
# tokens than that floor. Pack adjacent short scenes together up to this minimum.
GEMINI4_CACHE_FLOOR = 2_050


def pack_short_scenes_for_cache(
    scenes: Sequence[repo.SceneRow],
    *,
    model: str,
    min_tokens: int = GEMINI4_CACHE_FLOOR,
) -> list[list[repo.SceneRow]]:
    """Group adjacent short scenes for ``gemini-4-*`` models so each turn meets the cache floor."""
    if not scenes:
        return []
    if not model.startswith("gemini-4"):
        return [[sc] for sc in scenes]
    groups: list[list[repo.SceneRow]] = []
    cur: list[repo.SceneRow] = []
    tok = 0
    for sc in scenes:
        cur.append(sc)
        tok += sc.token_estimate
        if tok >= min_tokens:
            groups.append(cur)
            cur, tok = [], 0
    if cur:
        if groups:
            groups[-1].extend(cur)
        else:
            groups.append(cur)
    return groups


def group_parts(scenes: Sequence[repo.SceneRow], cap: int) -> list[list[repo.SceneRow]]:
    parts: list[list[repo.SceneRow]] = [[]]
    used = 0
    for sc in scenes:
        if parts[-1] and used + sc.token_estimate > cap:
            parts.append([])
            used = 0
        parts[-1].append(sc)
        used += sc.token_estimate
    return [p for p in parts if p]


class Translator:
    def __init__(
        self,
        db_path: Path,
        *,
        runner: LLMRunner,
        model: str,
        fallback: tuple[LLMRunner, str] | None = None,
        family: str = "",
        chain: Sequence[RouteEntry] = (),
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
        self._fallback_ids: set[int] = set()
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

    # ------------------------------------------------------------------ public entry points
    def translate_volume(
        self, volume_id: int, *, chapter_ids: Sequence[int] | None = None
    ) -> RunStats:
        """Translate (or resume) a whole volume or some of its chapters."""
        self._count_replays = True
        with open_db(self.db_path) as conn:
            chapters = [
                c
                for c in repo.list_chapters(conn, volume_id)
                if chapter_ids is None or c.id in chapter_ids
            ]
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=True)
            repo.set_volume_status(conn, volume_id, "translating")
            self._total_scenes = max(1, sum(len(repo.list_scenes(conn, c.id)) for c in chapters))
        self._run_chapters(ctx, [c.id for c in chapters])
        with open_db(self.db_path) as conn:
            self._finish_volume(conn, volume_id)
        return self._stats

    def retranslate_scene(self, scene_id: int) -> RunStats:
        """Local rewording fix: replay the earlier turns, redo only this scene."""
        with open_db(self.db_path) as conn:
            scene = repo.get_scene(conn, scene_id)
            chapter = repo.get_chapter(conn, scene.chapter_id)
            ctx = self._context(
                conn, chapter.volume_id, force=frozenset({scene_id}), use_cache=False
            )
            self._total_scenes = 1
            self._count_replays = False
            self._run_chapter(ctx, chapter.id, only_until=scene_id)
        return self._stats

    def fix_pronouns(
        self, volume_id: int, problems: dict[int, list[str]], *, standalone: bool = False
    ) -> RunStats:
        """Redo only lines flagged by pronoun QA: one targeted request per affected scene.

        The scene's session is replayed (no new translation), the flagged lines are asked again
        with each finding as the instruction. The stored turn stays as sent, so later scenes and
        later runs replay a prefix the provider has cached (ADR-0005). When ``standalone=True``
        and a scene has few flagged lines (<=12), send a compact ±2-line window instead of
        replaying the whole chapter history. Writes go through the human-lock guard; the
        runner's budget cap applies.
        """
        return self.fix_lines(volume_id, problems, mode="pronoun", standalone=standalone)

    def fix_lines(
        self,
        volume_id: int,
        problems: dict[int, list[str]],
        *,
        mode: FixMode,
        standalone: bool = False,
    ) -> RunStats:
        """Ask some lines again inside their replayed scene session (or standalone ±2 window
        when ``standalone=True`` and ``mode='pronoun'``); ``problems`` maps segment id → reasons.
        ``pronoun``: change only the address terms; ``redo``: translate again."""
        with open_db(self.db_path) as conn:
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            ctx.fix_mode = mode
            fix: dict[int, dict[int, list[str]]] = {}
            chapters: list[int] = []
            for seg_id, msgs in problems.items():
                seg = repo.get_segment(conn, seg_id)
                if seg.volume_id != volume_id:
                    continue
                fix.setdefault(seg.scene_id, {})[seg_id] = msgs
                if seg.chapter_id not in chapters:
                    chapters.append(seg.chapter_id)
            ctx.fix = fix
            self._total_scenes = max(1, len(fix))
            self._count_replays = False
        order = {c.id: c.ordinal for c in self._chapters_of(volume_id)}
        if standalone and mode == "pronoun":
            self._fix_pronouns_standalone(ctx, fix)
            return self._stats
        self._run_chapters(ctx, sorted(chapters, key=lambda c: order.get(c, 0)))
        return self._stats

    def _fix_pronouns_standalone(self, ctx: _Ctx, fix: dict[int, dict[int, list[str]]]) -> None:
        """Compact ±2-line window pronoun fix per scene (falls back to session replay when a
        scene has more than ``STANDALONE_PRONOUN_FIX_LIMIT`` flagged lines)."""
        replay_chapters: list[int] = []
        replay_fix: dict[int, dict[int, list[str]]] = {}
        with open_db(self.db_path) as conn:
            sys_msg = Message(
                role="system", content=prompt.pronoun_fix_system_prompt(ctx.bible, ctx.lang)
            )
            for scene_id, findings in fix.items():
                if len(findings) > STANDALONE_PRONOUN_FIX_LIMIT:
                    sc = repo.get_scene(conn, scene_id)
                    replay_fix[scene_id] = findings
                    if sc.chapter_id not in replay_chapters:
                        replay_chapters.append(sc.chapter_id)
                    continue
                if self.cancel.is_set() or self._abort.is_set():
                    return
                self._await_offpeak()
                self._begin_scene()
                try:
                    while True:
                        try:
                            self._fix_scene_standalone(conn, ctx, scene_id, findings, sys_msg)
                            break
                        except AccountError as exc:
                            if not self._switch_after(self._tls.index, self._tls.route, exc):
                                raise
                            self._begin_scene()
                            self._await_offpeak()
                finally:
                    self._end_scenes()
        if replay_fix:
            ctx.fix = replay_fix
            order = {c.id: c.ordinal for c in self._chapters_of(ctx.volume.id)}
            self._run_chapters(ctx, sorted(replay_chapters, key=lambda c: order.get(c, 0)))

    def _fix_scene_standalone(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene_id: int,
        findings: dict[int, list[str]],
        sys_msg: Message,
    ) -> None:
        scene = repo.get_scene(conn, scene_id)
        chapter = repo.get_chapter(conn, scene.chapter_id)
        segs = repo.list_segments(conn, scene_id=scene.id)
        if not segs:
            self._tick(reused=True)
            return
        trs = repo.get_translations(conn, [s.id for s in segs])
        targets = {
            s.ordinal: s
            for s in segs
            if s.id in findings and s.id in trs and not trs[s.id].human_locked
        }
        if not targets:
            self._tick(reused=True)
            return
        idx_by_ord = {s.ordinal: i for i, s in enumerate(segs)}
        keep_idx: set[int] = set()
        for ord_ in targets:
            i = idx_by_ord[ord_]
            keep_idx.update(range(max(0, i - 2), min(len(segs), i + 3)))
        window_segs = [segs[i] for i in sorted(keep_idx) if segs[i].id in trs]
        present = ctx.bible.present_characters(" ".join(s.plain_text for s in window_segs))
        narr_id = ctx.bible.narrator_at(ctx.volume.ordinal, chapter.ordinal)
        if narr_id:
            present.add(narr_id)
        for s in window_segs:
            for note in parse_notes(trs[s.id].notes or ""):
                for code in (note.speaker, note.addressee):
                    who = ctx.bible.character(code)
                    if who is not None:
                        present.add(who.id)
        at = (ctx.volume.ordinal, chapter.ordinal, window_segs[0].ordinal)
        until = (ctx.volume.ordinal, chapter.ordinal, window_segs[-1].ordinal)
        edges = ctx.bible.edges_for(present, at, until)
        utts = repo.list_utterances(conn, [s.id for s in targets.values()])
        ordinal_of = {s.id: o for o, s in targets.items()}
        utt_ids = [
            f"{ordinal_of[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
            for u in utts
        ]
        context_items = [
            (
                s.ordinal,
                s.source_text,
                trs[s.id].base_text,
                trs[s.id].notes,
                findings.get(s.id, []) if s.ordinal in targets else [],
            )
            for s in window_segs
        ]
        ask = prompt.pronoun_fix_standalone_request(
            bible=ctx.bible,
            edges=edges,
            context_items=context_items,
            utterances=utt_ids,
            lang=ctx.lang,
        )
        try:
            reply = self._complete(
                self.runner,
                self.model,
                [sys_msg, Message(role="user", content=ask)],
                "translate.pronoun_fix",
            )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise
        except LLMError as exc:
            logger.warning("soát xưng hô (standalone) cho cảnh %d thất bại: %s", scene.id, exc)
            self._tick(reused=False)
            return
        accepted: dict[int, ParsedLine] = {}
        short: dict[int, ParsedLine] = {}
        problems = self._accept(
            parse_output(reply), targets, accepted, short, targets, lang=ctx.lang
        )
        for ordinal, line in short.items():
            old = trs[targets[ordinal].id].base_text
            if len(line.text) >= 0.9 * len(old):
                accepted[ordinal] = line
                problems.pop(ordinal, None)
        for ordinal, line in accepted.items():
            seg = targets[ordinal]
            notes = _merge_notes(trs[seg.id].notes, line)
            self._write(conn, seg, line.text, "llm", notes, "", None, fixing=True)
        if problems:
            logger.warning("soát xưng hô cho cảnh %d bị loại các dòng %s", scene.id, problems)
            with transaction(conn):
                for ordinal, why in problems.items():
                    repo.record_attempt(
                        conn,
                        segment_id=targets[ordinal].id,
                        text=reply[:2000],
                        origin="llm",
                        model=self.model,
                        cache_key=None,
                        valid=False,
                        error=redact(f"soát xưng hô: {why}")[:500],
                    )
            with self._lock:
                self._stats.segments_failed += len(problems)
        self._tick(reused=False)

    def _should_refine_scene(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        scene_id: int,
        segs: list[repo.SegmentRow],
        hints: dict[int, list[str]],
        policy: RefinePolicy,
    ) -> bool:
        """Conditional gating for refine passes (CONTEXTROUTER pattern, opt-in via policy)."""
        if policy == "all":
            return True
        if any(s.id in hints for s in segs):
            return True
        if policy == "dialogue":
            return bool(repo.list_utterances(conn, [s.id for s in segs]))
        # policy == "flagged": also keep scenes with >= 3 distinct characters (including those
        # named in utterance notes, matching _refine_scene).
        present = ctx.bible.present_characters(" ".join(s.plain_text for s in segs))
        narr_id = ctx.bible.narrator_at(ctx.volume.ordinal, chapter.ordinal)
        if narr_id:
            present.add(narr_id)
        for tr in repo.get_translations(conn, [s.id for s in segs]).values():
            for note in parse_notes(tr.notes or ""):
                for code in (note.speaker, note.addressee):
                    who = ctx.bible.character(code)
                    if who is not None:
                        present.add(who.id)
        return len(present) >= 3

    def refine_volume(
        self,
        volume_id: int,
        *,
        chapter_ids: Sequence[int] | None = None,
        force: bool = False,
        mode: RefineMode = "editor",
        policy: RefinePolicy = "all",
    ) -> RunStats:
        """Diff-only literary editorial pass over translated, unlocked segments (resumable).

        ``editor``: each scene's EN source + VI draft go to a standalone editor with the
        effective pronoun edges and open QA warnings. ``session``: the cached translation
        session of each chapter part is replayed and asked to proofread every scene right after
        its own answer (input almost all cache hits). Either way only lines ``[n]`` that need
        fixing come back, they pass the same guards (``_apply_edits``) and scenes are
        checkpointed. ``policy`` optionally skips clean scenes (``all`` by default).
        """
        if mode == "session":
            return self._review_volume(
                volume_id, chapter_ids=chapter_ids, force=force, policy=policy
            )
        self._count_replays = True
        with open_db(self.db_path) as conn:
            chapters = [
                c
                for c in repo.list_chapters(conn, volume_id)
                if chapter_ids is None or c.id in chapter_ids
            ]
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            version = prompt.version_for(prompt.REFINE_PROMPT_VERSION, ctx.lang)
            tag = f"{version}@{self.model}@{self.thinking}"
            refined = set() if force else _refined_drafts(conn, volume_id, tag)
            done_scenes: set[int] = set()
            skipped_scenes: set[int] = set()
            all_issues = repo.list_qa_issues(conn, volume_id=volume_id)
            qa_by_seg: dict[int, list[str]] = {}
            for iss in all_issues:
                if iss.segment_id is not None and iss.code not in {"untranslated", "override"}:
                    qa_by_seg.setdefault(iss.segment_id, []).append(f"[{iss.code}] {iss.message}")
            work: list[tuple[repo.ChapterRow, repo.SceneRow, object]] = []
            for ch in chapters:
                narrator_id = ctx.bible.narrator_at(ctx.volume.ordinal, ch.ordinal)
                narrator = ctx.bible.by_id(narrator_id) if narrator_id else None
                for sc in repo.list_scenes(conn, ch.id):
                    segs = repo.list_segments(conn, scene_id=sc.id)
                    if not self._should_refine_scene(conn, ctx, ch, sc.id, segs, qa_by_seg, policy):
                        skipped_scenes.add(sc.id)
                        work.append((ch, sc, narrator))
                        continue
                    work.append((ch, sc, narrator))
                    if refined and (sc.id, _draft_hash(conn, sc.id)) in refined:
                        done_scenes.add(sc.id)
            self._total_scenes = max(1, len(work))
        sys_msg = Message(role="system", content=prompt.refine_system_prompt(ctx.bible, ctx.lang))
        # Each scene is an independent 1-shot editorial call, so parallelize across scenes
        # (not just chapters) to keep single-chapter refine fast.
        todo: list[tuple[repo.ChapterRow, repo.SceneRow, object]] = []
        for item in work:
            if item[1].id in done_scenes:
                self._tick(reused=True)
            elif item[1].id in skipped_scenes:
                self._tick(reused=False)
            else:
                todo.append(item)

        def _run_one(item: tuple[repo.ChapterRow, repo.SceneRow, object]) -> None:
            ch, sc, narrator = item
            if self.cancel.is_set() or self._abort.is_set():
                return
            try:
                with open_db(self.db_path) as conn:
                    self._refine_scene(conn, ctx, ch, sc, sys_msg, narrator, qa_by_seg, tag)
            except Cancelled:
                return
            except _SAVE_ERRORS:
                self._abort.set()
                raise

        if self.concurrency == 1 or len(todo) <= 1:
            for item in todo:
                _run_one(item)
        else:
            self._run_pool(_run_one, todo)
        if self.cancel.is_set():
            raise Cancelled  # like the other modes: stopped halfway is not "done"
        return self._stats

    def _review_volume(
        self,
        volume_id: int,
        *,
        chapter_ids: Sequence[int] | None,
        force: bool,
        policy: RefinePolicy = "all",
    ) -> RunStats:
        with open_db(self.db_path) as conn:
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            version = prompt.version_for(prompt.REVIEW_VERSION, ctx.lang)
            tag = f"{version}@{self.model}@{self.thinking}"
            refined = set() if force else _refined_drafts(conn, volume_id, tag)
            done: set[int] = set()
            skipped: set[int] = set()
            hints: dict[int, list[str]] = {}
            for iss in repo.list_qa_issues(conn, volume_id=volume_id):
                if iss.segment_id is not None and iss.code not in {"untranslated", "override"}:
                    hints.setdefault(iss.segment_id, []).append(f"[{iss.code}] {iss.message}")
            review: dict[int, dict[int, list[str]]] = {}
            chapters: list[int] = []
            for ch in repo.list_chapters(conn, volume_id):
                if chapter_ids is not None and ch.id not in chapter_ids:
                    continue
                for sc in repo.list_scenes(conn, ch.id):
                    if refined and (sc.id, _draft_hash(conn, sc.id)) in refined:
                        done.add(sc.id)
                        continue
                    segs = repo.list_segments(conn, scene_id=sc.id)
                    if not self._should_refine_scene(conn, ctx, ch, sc.id, segs, hints, policy):
                        skipped.add(sc.id)
                        continue
                    review[sc.id] = {s.id: hints[s.id] for s in segs if s.id in hints}
                    if ch.id not in chapters:
                        chapters.append(ch.id)
            ctx.review, ctx.review_tag = review, tag
            # Tick checkpointed scenes only once the total is known, or progress reads "2/1".
            self._total_scenes = max(1, len(review) + len(done) + len(skipped))
            for _ in done:
                self._tick(reused=True)
            for _ in skipped:
                self._tick(reused=False)
            self._count_replays = False
        self._run_chapters(ctx, chapters)
        return self._stats

    def _refine_scene(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        scene: repo.SceneRow,
        sys_msg: Message,
        narrator: object,
        qa_by_seg: dict[int, list[str]],
        tag: str,
    ) -> None:

        segs = repo.list_segments(conn, scene_id=scene.id)
        if not segs:
            self._tick(reused=True)
            return
        trs = repo.get_translations(conn, [s.id for s in segs])
        locked = sum(1 for s in segs if s.id in trs and trs[s.id].human_locked)
        with self._lock:
            self._stats.segments_locked += locked
        targets = [s for s in segs if s.id in trs and not trs[s.id].human_locked]
        if not targets:
            self._tick(reused=True)
            return
        text = " ".join(s.plain_text for s in segs)
        present = ctx.bible.present_characters(text)
        narr_char = narrator if isinstance(narrator, Character) else None
        if narr_char is not None:
            present.add(narr_char.id)
        for tr in trs.values():
            for note in parse_notes(tr.notes or ""):
                for code in (note.speaker, note.addressee):
                    who = ctx.bible.character(code)
                    if who is not None:
                        present.add(who.id)
        at = (ctx.volume.ordinal, chapter.ordinal, segs[0].ordinal)
        until = (ctx.volume.ordinal, chapter.ordinal, segs[-1].ordinal)
        edges = ctx.bible.edges_for(present, at, until)

        # Split large scenes into editor batches (~5k source tokens max per call).
        batches: list[list[repo.SegmentRow]] = []
        cur: list[repo.SegmentRow] = []
        tok = 0
        for s in targets:
            est = estimate_source_tokens(s.source_text, ctx.lang)
            if cur and tok + est > 5_000:
                batches.append(cur)
                cur, tok = [], 0
            cur.append(s)
            tok += est
        if cur:
            batches.append(cur)

        # Edits go to the translations only; the stored turn stays as sent (ADR-0005),
        # and replays show a scene's current text only when working on it.
        scene_ok = True
        for batch in batches:
            if self.cancel.is_set() or self._abort.is_set():
                return
            try:
                self._await_offpeak()
            except Cancelled:
                return
            reply = self._editor_call(
                ctx, chapter, scene, batch, trs, sys_msg, edges, narr_char, qa_by_seg
            )
            if reply is None:
                scene_ok = False
                break
            by_ord = {s.ordinal: s for s in batch}
            self._record_unresolved(conn, ctx, by_ord, trs, reply)
            self._apply_edits(conn, ctx, chapter, by_ord, trs, parse_output(reply))
        if scene_ok:
            with transaction(conn):
                repo.add_event(
                    conn,
                    volume_id=ctx.volume.id,
                    kind="refine.scene",
                    payload={
                        "scene_id": scene.id,
                        "tag": tag,
                        "draft": _draft_hash(conn, scene.id),
                    },
                )
            with self._lock:
                self._stats.scenes += 1
        self._tick(reused=False)

    def _editor_call(
        self,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        scene: repo.SceneRow,
        batch: list[repo.SegmentRow],
        trs: dict[int, repo.TranslationRow],
        sys_msg: Message,
        edges: list[Edge],
        narr_char: Character | None,
        qa_by_seg: dict[int, list[str]],
    ) -> str | None:
        """One standalone editor request (``--mode editor``); None when the call failed."""
        # base_text, not text: the editor revises the model's own text; rules run again after.
        items = [(s.ordinal, s.source_text, trs[s.id].base_text, trs[s.id].notes) for s in batch]
        hints = {s.ordinal: qa_by_seg[s.id] for s in batch if s.id in qa_by_seg}
        req_text = prompt.refine_scene_request(
            title=chapter.title,
            scene_no=scene.ordinal,
            bible=ctx.bible,
            edges=edges,
            narrator=narr_char,
            items=items,
            qa_hints=hints or None,
            lang=ctx.lang,
        )
        try:
            return self._complete(
                self.runner,
                self.model,
                [sys_msg, Message(role="user", content=req_text)],
                "translate.refine",
            )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            self._abort.set()
            raise
        except LLMError as exc:
            logger.warning("biên tập cảnh %d thất bại: %s", scene.id, exc)
            return None

    def _record_unresolved(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        by_ord: dict[int, repo.SegmentRow],
        trs: dict[int, repo.TranslationRow],
        reply: str,
    ) -> None:
        """Keep the editor's ``? [n] reason`` doubts for the QA inbox instead of a guessed fix.

        Bound to the text *before* this reply's edits: a line the same reply also fixed no
        longer matches, so a defect is fixed or reported, never both.
        """
        # Every line this reply covered is recorded, doubted or not: a later pass that read the
        # same text and raised nothing retires an earlier doubt (volume_checks.unresolved_issues).
        reviewed: dict[str, str] = {}
        for seg in by_ord.values():
            tr = trs.get(seg.id)
            if tr is not None and not tr.human_locked:
                reviewed[str(seg.id)] = volume_checks.text_key(tr.text)
        doubts = {
            str(by_ord[o].id): reason[:300]
            for o, reason in parse_unresolved(reply).items()
            if o in by_ord and str(by_ord[o].id) in reviewed
        }
        if not reviewed:
            return
        with transaction(conn):
            repo.add_event(
                conn,
                volume_id=ctx.volume.id,
                kind=volume_checks.UNRESOLVED_EVENT,
                payload={"reviewed": reviewed, "doubts": doubts},
            )

    def _apply_edits(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        by_ord: dict[int, repo.SegmentRow],
        trs: dict[int, repo.TranslationRow],
        parsed: dict[int, ParsedLine],
    ) -> bool:
        """Write the editor's lines that pass every guard; True when something changed.

        A line is refused when its placeholders break, it lost text, or it adds a QA warning
        the draft did not have (a lost quote, merged utterances, a pronoun slip).
        """
        segs = [by_ord[o] for o in parsed if o in by_ord]
        utts: dict[int, list[repo.UtteranceRow]] = {}
        for u in repo.list_utterances(conn, [s.id for s in segs]):
            utts.setdefault(u.segment_id, []).append(u)
        allowed = leftovers.allowed_words(ctx.bible)
        changed = False
        for ordinal, line in parsed.items():
            seg = by_ord.get(ordinal)
            if seg is None or seg.id not in trs:
                continue
            old_tr = trs[seg.id]
            # The editor saw base_text (pre-rules), so its answer is compared with that.
            old_base = old_tr.base_text
            issue = check_line(seg.source_text, line.text)
            if issue is None:
                issue = refine_problem(
                    old_base, line.text, source_text=seg.source_text, lang=ctx.lang
                )
            if issue is None:
                lp = length_problem(seg.source_text, line.text, lang=ctx.lang)
                if lp == SHORT and len(line.text) >= 0.85 * len(old_base):
                    lp = None
                issue = lp
            new_text = polish(seg.source_text, line.text)
            new_notes = _merge_notes(old_tr.notes, line)
            if issue is None:
                worse: list[str] = []
                # QA is judged on what would be stored: the draft's text is after the rules, so
                # the candidate is too (a rule fixing "Senpai" must not make every edit "worse").
                ruled, _used = rules.apply_rules(
                    seg.source_text, repo.nfc(new_text), self._rules_for(conn, seg.volume_id)
                )
                # Also judge the new text by the draft's own speaker/addressee notes: an edit
                # may not re-assign an utterance just to make a pronoun slip look right
                # (benchmark ch.3 #132). The pronoun table wins over the editor; a refused line
                # keeps the draft.
                for notes in dict.fromkeys((new_notes, old_tr.notes)):
                    for msg in line_checks.regressions(
                        seg,
                        old_tr,
                        ruled,
                        notes,
                        utts.get(seg.id, []),
                        ctx.bible,
                        ctx.volume.ordinal,
                        {chapter.id: chapter.ordinal},
                        allowed,
                        lang=ctx.lang,
                    ):
                        if msg not in worse:
                            worse.append(msg)
                if worse:
                    issue = "QA kém hơn bản nháp: " + "; ".join(worse)
            if issue is not None:
                logger.warning("biên tập bị từ chối ở đoạn %d: %s", seg.id, issue)
                with transaction(conn):
                    repo.record_attempt(
                        conn,
                        segment_id=seg.id,
                        text=line.text[:2000],
                        origin="llm",
                        model=self.model,
                        cache_key=None,
                        valid=False,
                        error=redact(f"refine: {issue}")[:500],
                    )
                with self._lock:
                    self._stats.segments_failed += 1
                    self._stats.edits_rejected += 1
                continue
            if repo.nfc(new_text) == old_base and new_notes == old_tr.notes:
                continue
            self._write(conn, seg, new_text, "llm", new_notes, "", None, fixing=True)
            with self._lock:
                self._stats.edits_accepted += 1
            changed = True
        return changed

    def _chapters_of(self, volume_id: int) -> list[repo.ChapterRow]:
        with open_db(self.db_path) as conn:
            return repo.list_chapters(conn, volume_id)

    def _await_offpeak(self) -> None:
        """Pause between scenes while DeepSeek charges full price (opt-in).

        Naps are at most a minute so Stop is noticed quickly; a scene already running finishes.
        Only DeepSeek's own API has a half-price window, so other models never wait.
        """
        if not self.offpeak_only or not has_offpeak(self.model, self.runner.vendor):
            return
        while (wait := seconds_until_offpeak(self._now())) > 0:
            # The app translates this form (desktop/app/src/lib/progress.ts).
            self.progress(0.0, f"chờ giờ thấp điểm DeepSeek (~{int(wait // 60)} phút)")
            if self._sleep(min(wait, 60.0)) or self._abort.is_set():
                raise Cancelled

    def _fix_scene(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        findings: dict[int, list[str]],
        history: list[Message],
        response: str,
    ) -> None:
        """Redo flagged lines in the replayed session. ``response`` is the scene as the book has
        it now; the stored turn and the history later scenes replay stay as first sent."""
        targets = {s.ordinal: s for s in need if s.id in findings}  # locked lines are not in need
        if not targets:
            return
        current = repo.get_translations(conn, [s.id for s in targets.values()])
        utts = repo.list_utterances(conn, [s.id for s in targets.values()])
        ordinal_of = {s.id: o for o, s in targets.items()}
        utt_ids = [
            f"{ordinal_of[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
            for u in utts
        ]
        wanted = {o: findings[s.id] for o, s in targets.items()}
        if ctx.fix_mode == "redo":
            ask = prompt.redo_request(wanted, utterances=utt_ids, lang=ctx.lang)
        else:
            ask = prompt.pronoun_fix_request(wanted, utterances=utt_ids)
        label = "dịch lại" if ctx.fix_mode == "redo" else "soát xưng hô"
        messages = [*history, Message(role="assistant", content=response)]
        messages.append(Message(role="user", content=ask))
        purpose = "translate.redo" if ctx.fix_mode == "redo" else "translate.pronoun_fix"
        try:
            reply = self._complete(self.runner, self.model, messages, purpose)
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every later scene would fail the same way; the job must say so
        except LLMError as exc:
            logger.warning("%s cho cảnh %d thất bại: %s", label, scene.id, exc)
            return  # the old text stays; QA keeps flagging it
        accepted: dict[int, ParsedLine] = {}
        short: dict[int, ParsedLine] = {}
        problems = self._accept(
            parse_output(reply), targets, accepted, short, targets, lang=ctx.lang
        )
        for ordinal, line in short.items():
            # Terse dialogue was often accepted short in the first place: a fix that is not
            # shorter than the text it replaces is fine. A redo replaces text the user rejected
            # (often English left as is), so its length says nothing: accept it like the first
            # pass accepts a short line.
            old = current[targets[ordinal].id].base_text
            if ctx.fix_mode == "redo" or len(line.text) >= 0.9 * len(old):
                accepted[ordinal] = line
                problems.pop(ordinal, None)
        for ordinal, line in accepted.items():
            seg = targets[ordinal]
            notes = _merge_notes(current[seg.id].notes, line)
            # No cache key: a fix answers a different request than the scene translation.
            self._write(conn, seg, line.text, "llm", notes, "", None, fixing=True)
        if problems:
            logger.warning("%s cho cảnh %d bị loại các dòng %s", label, scene.id, problems)
            with transaction(conn):
                for ordinal, why in problems.items():
                    repo.record_attempt(
                        conn,
                        segment_id=targets[ordinal].id,
                        text=reply[:2000],
                        origin="llm",
                        model=self.model,
                        cache_key=None,
                        valid=False,
                        error=redact(f"{label}: {why}")[:500],
                    )
            with self._lock:
                self._stats.segments_failed += len(problems)

    def _review_scene(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        history: list[Message],
        response: str,
    ) -> None:
        """Ask the translating session to proofread the scene it just answered (diff-only).

        ``response`` is the scene as the book has it now, not as first sent: an edit proposed
        against the old answer could undo a fix made since."""
        assert ctx.review is not None
        if self.cancel.is_set() or self._abort.is_set():
            raise Cancelled
        self._await_offpeak()
        hints_by_seg = ctx.review.get(scene.id, {})
        ask = prompt.self_review_request(
            [s.ordinal for s in need],
            {s.ordinal: hints_by_seg[s.id] for s in need if s.id in hints_by_seg},
            lang=ctx.lang,
        )
        messages = [
            *history,
            Message(role="assistant", content=response),
            Message(role="user", content=ask),
        ]
        ok = True
        try:
            reply = self._complete(self.runner, self.model, messages, "translate.review")
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every later scene would fail the same way; the job must say so
        except LLMError as exc:
            logger.warning("tự soát cảnh %d thất bại: %s", scene.id, exc)
            ok = False
        else:
            trs = repo.get_translations(conn, [s.id for s in need])
            by_ord = {s.ordinal: s for s in need}
            self._record_unresolved(conn, ctx, by_ord, trs, reply)
            # The stored turn stays as sent: rewriting it would break the cached prefix of every
            # later replay (ADR-0005); edits live in the translations only.
            self._apply_edits(conn, ctx, chapter, by_ord, trs, parse_output(reply))
        if ok:
            with transaction(conn):
                repo.add_event(
                    conn,
                    volume_id=ctx.volume.id,
                    kind="refine.scene",
                    payload={
                        "scene_id": scene.id,
                        "tag": ctx.review_tag,
                        "draft": _draft_hash(conn, scene.id),
                    },
                )
            with self._lock:
                self._stats.scenes += 1
        self._tick(reused=False)

    def retranslate_for_bible(self, volume_id: int, character_ids: set[str]) -> RunStats:
        """Bible fix: redo, in order, every scene where a changed character appears (mode 2).

        Retranslated scenes replace their stored turns, so later scenes of the run see the new
        answers; unaffected scenes keep theirs as sent (ADR-0005). Lines to replace are flagged
        ``stale`` before the first call, so a run that stops early leaves no old text unmarked;
        asked again with the same notebook, it redoes only the scenes it had not finished.
        """
        with open_db(self.db_path) as conn:
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            affected: dict[int, int] = {}  # scene id → chapter id, in reading order
            for ch in repo.list_chapters(conn, volume_id):
                # The narrator is in every scene of their chapter, named or not.
                narrator = ctx.bible.narrator_at(ctx.volume.ordinal, ch.ordinal)
                for sc in repo.list_scenes(conn, ch.id):
                    segs = repo.list_segments(conn, scene_id=sc.id)
                    text = " ".join(s.plain_text for s in segs)
                    present = ctx.bible.present_characters(text) | (
                        {narrator} if narrator else set()
                    )
                    # Utterance notes ⟦n#k|sp>to⟧ record who spoke to whom even when unnamed.
                    for tr in repo.get_translations(conn, [s.id for s in segs]).values():
                        for note in parse_notes(tr.notes or ""):
                            for code in (note.speaker, note.addressee):
                                who = ctx.bible.character(code)
                                if who is not None:
                                    present.add(who.id)
                    if present & character_ids:
                        affected[sc.id] = ch.id
            started = repo.latest_event(conn, volume_id=volume_id, kind=BIBLE_REDO_EVENT) or {}
            earlier: set[int] = set()
            if started.get("bible") == ctx.digest and not started.get("done"):
                earlier = set(started["scenes"])
                left = self._not_redone(conn, ctx, earlier)
                affected = {s: c for s, c in affected.items() if s in left or s not in earlier}
            if self.runner.provider.name != repo.DRY_RUN_MODEL:  # its echo replaces no line
                with transaction(conn):
                    segs = [s for sc in affected for s in repo.list_segments(conn, scene_id=sc)]
                    repo.flag_stale(conn, segment_ids=[s.id for s in segs])
                    repo.add_event(
                        conn,
                        volume_id=volume_id,
                        kind=BIBLE_REDO_EVENT,
                        payload={"bible": ctx.digest, "scenes": sorted(earlier | set(affected))},
                    )
            self._total_scenes = max(1, len(affected))
            self._count_replays = False
        # No text is cleared up front: each forced scene replaces a row only when a valid new
        # line exists, so a refusal or a cancel leaves the old text in place (flagged "stale").
        ctx.force = frozenset(affected)
        self._run_chapters(ctx, list(dict.fromkeys(affected.values())))
        with open_db(self.db_path) as conn:
            self._finish_volume(conn, volume_id)
            scenes = earlier | set(affected)
            # Only now is the request carried out: a run stopped while its last scenes were in
            # flight has them all, and the same request must finish without paying again.
            if self.runner.provider.name != repo.DRY_RUN_MODEL and not self._not_redone(
                conn, ctx, scenes
            ):
                repo.add_event(
                    conn,
                    volume_id=volume_id,
                    kind=BIBLE_REDO_EVENT,
                    payload={"bible": ctx.digest, "scenes": sorted(scenes), "done": True},
                )
        return self._stats

    @staticmethod
    def _not_redone(conn: sqlite3.Connection, ctx: _Ctx, scene_ids: set[int]) -> set[int]:
        """Scenes with an old or missing line, or last translated with another notebook (a
        refine or pronoun fix may have cleared the ``stale`` flag of a line since)."""
        turns = repo.get_scene_turns(conn, sorted(scene_ids))
        left: set[int] = set()
        for scene_id in scene_ids:
            trs = repo.get_translations(
                conn, ids := [s.id for s in repo.list_segments(conn, scene_id=scene_id)]
            )
            turn = turns.get(scene_id)
            if (
                turn is None
                or turn.snapshot_hash != ctx.digest
                or any(i not in trs or trs[i].flag == "stale" for i in ids)
            ):
                left.add(scene_id)
        return left

    # ------------------------------------------------------------------ orchestration
    def _conn(self) -> sqlite3.Connection:
        return connect(self.db_path)

    def _context(
        self, conn: sqlite3.Connection, volume_id: int, *, force: frozenset[int], use_cache: bool
    ) -> _Ctx:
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
        return _Ctx(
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

    def _run_chapters(self, ctx: _Ctx, chapter_ids: list[int]) -> None:
        errors: list[BaseException] = []

        def work(chapter_id: int) -> None:
            try:
                self._run_chapter(ctx, chapter_id)
            except Cancelled:
                pass
            except _ABORT_ERRORS as exc:
                logger.error("chương %d: %s; dừng lượt chạy", chapter_id, exc)
                self._abort.set()
                errors.append(exc)
            except BaseException as exc:  # surfaced after the pool drains
                if isinstance(exc, _SAVE_ERRORS):
                    self._abort.set()
                errors.append(exc)
                if not is_disk_full(exc):  # the one message at the end says it all
                    logger.exception("chương %d thất bại", chapter_id)

        self._run_pool(work, chapter_ids)
        if self.cancel.is_set():
            raise Cancelled
        if errors:
            raise errors[0]

    def _finish_volume(self, conn: sqlite3.Connection, volume_id: int) -> None:
        segs = repo.list_segments(conn, volume_id=volume_id)
        done = repo.get_translations(conn, [s.id for s in segs])
        repo.set_volume_status(
            conn, volume_id, "translated" if len(done) == len(segs) else "translating"
        )
        repo.add_event(
            conn, volume_id=volume_id, kind="translate.done", payload=self._stats.model_dump()
        )

    def _run_chapter(self, ctx: _Ctx, chapter_id: int, *, only_until: int | None = None) -> None:
        conn = self._conn()
        try:
            chapter = repo.get_chapter(conn, chapter_id)
            scenes = repo.list_scenes(conn, chapter_id)
            parts = group_parts(scenes, self.session_cap)
            for part_no, part in enumerate(parts, start=1):
                if only_until is not None and only_until not in {s.id for s in part}:
                    continue
                prev = parts[part_no - 2] if part_no > 1 else []
                self._run_part(conn, ctx, chapter, part, part_no, len(parts), only_until, prev)
        finally:
            conn.close()

    # ------------------------------------------------------------------ one session
    def _run_part(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        part: list[repo.SceneRow],
        part_no: int,
        part_count: int,
        only_until: int | None,
        prev_part: list[repo.SceneRow] | None = None,
    ) -> None:
        seg_by_scene = {sc.id: repo.list_segments(conn, scene_id=sc.id) for sc in part}
        all_segs = [s for sc in part for s in seg_by_scene[sc.id]]
        if not all_segs:
            return
        first, last = all_segs[0].ordinal, all_segs[-1].ordinal
        text = " ".join(s.plain_text for s in all_segs)
        present = ctx.bible.present_characters(text)
        vol = ctx.volume.ordinal
        # A first-person narrator rarely names themself: name matching alone drops them and
        # every narrator↔X edge, the pairs that matter most.
        narrator_id = ctx.bible.narrator_at(vol, chapter.ordinal)
        narrator = ctx.bible.by_id(narrator_id) if narrator_id else None
        if narrator is not None:
            present.add(narrator.id)
        edges = ctx.bible.edges_for(
            present, (vol, chapter.ordinal, first), (vol, chapter.ordinal, last)
        )
        narrators = [
            f"{c.code} xưng “{c.narrator_self}”"
            for c in ctx.bible.characters
            if c.narrator_self and c.id in present
        ]
        chapter_msg = prompt.chapter_message(
            title=chapter.title,
            part=part_no,
            parts=part_count,
            source_lines=[(s.ordinal, s.source_text) for s in all_segs],
            bible=ctx.bible,
            edges=edges,
            narrators=narrators,
            narrator=narrator,
            scene_starts=frozenset(
                seg_by_scene[sc.id][0].ordinal for sc in part[1:] if seg_by_scene[sc.id]
            ),
            previous=self._previous_tail(conn, prev_part or []),
            lang=ctx.lang,
        )
        pairs_map: dict[int, str] = {}
        meta_map: dict[int, tuple[repo.ChapterRow, str | None]] = {}
        dyn_map: dict[int, str] = {}
        for sc in part:
            narr_id = narrator.id if narrator else None
            meta_map[sc.id] = (chapter, narr_id)
            pairs_map[sc.id] = self._pairs_for(ctx, chapter, seg_by_scene[sc.id], narr_id)
            if ctx.noun_bank is not None:
                sc_text = " ".join(s.plain_text for s in seg_by_scene[sc.id])
                dyn_map[sc.id] = render_dynamic_context(ctx.noun_bank, sc_text)
        self._tls.scene_pairs = pairs_map
        self._tls.scene_meta = meta_map
        self._tls.scene_dynamic = dyn_map
        context_hash = hashlib.sha256((ctx.system + "\x1e" + chapter_msg).encode()).hexdigest()[:24]
        history: list[Message] = [
            Message(role="system", content=ctx.system),
            Message(role="user", content=chapter_msg),
            Message(role="assistant", content=prompt.ACK),
        ]
        turns = repo.get_scene_turns(conn, [sc.id for sc in part])
        utterances = repo.list_utterances(conn, [s.id for s in all_segs])
        utt_by_seg: dict[int, list[repo.UtteranceRow]] = {}
        for u in utterances:
            utt_by_seg.setdefault(u.segment_id, []).append(u)

        try:
            self._run_scenes(
                conn,
                ctx,
                chapter,
                part,
                only_until,
                seg_by_scene,
                history,
                turns,
                utt_by_seg,
                context_hash,
            )
        finally:
            self._tls.scene_pairs = {}
            self._tls.scene_meta = {}
            self._tls.scene_dynamic = {}
            self._end_scenes()

    def _run_scenes(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        part: list[repo.SceneRow],
        only_until: int | None,
        seg_by_scene: dict[int, list[repo.SegmentRow]],
        history: list[Message],
        turns: dict[int, repo.SceneTurnRow],
        utt_by_seg: dict[int, list[repo.UtteranceRow]],
        context_hash: str,
    ) -> None:
        for scene in part:
            if self.cancel.is_set() or self._abort.is_set():
                raise Cancelled
            self._begin_scene()
            self._await_offpeak()
            segs = seg_by_scene[scene.id]
            translations = repo.get_translations(conn, [s.id for s in segs])
            locked = {sid for sid, t in translations.items() if t.human_locked}
            need = [s for s in segs if s.id not in locked]
            forced = scene.id in ctx.force
            turn = turns.get(scene.id)
            replay = ctx.fix if ctx.fix is not None else ctx.review
            if replay is not None:
                if turn is None or not all(s.id in translations for s in need):
                    # Never translate in fix/review mode: an unfinished scene stays as it is.
                    if scene.id in replay:
                        logger.warning("cảnh %d chưa dịch xong; bỏ qua bước sửa/soát", scene.id)
                        if ctx.fix is not None and ctx.fix_mode == "redo":
                            # Asked lines that were not redone: the job must not read "0 lỗi".
                            with self._lock:
                                self._stats.segments_failed += len(replay[scene.id])
                        self._tick(reused=False)
                    if turn is not None:  # later scenes were translated with it in history
                        history += [
                            Message(role="user", content=turn.request),
                            Message(role="assistant", content=turn.response),
                        ]
                    continue
                history += [Message(role="user", content=turn.request)]
                # The scene being worked on is shown as the book has it now (fixes, reviews and
                # hand edits included), so no edit is proposed against an older answer...
                current = _scene_answer(conn, segs)
                if ctx.fix is not None:
                    findings = ctx.fix.get(scene.id)
                    if findings:
                        self._fix_scene(conn, ctx, scene, need, findings, history, current)
                        self._tick(reused=False)
                elif scene.id in replay:
                    self._review_scene(conn, ctx, chapter, scene, need, history, current)
                # ...while later scenes replay the answer exactly as it was sent: that prefix is
                # what the provider cached (ADR-0005).
                history.append(Message(role="assistant", content=turn.response))
                continue
            if turn is not None and not forced and all(s.id in translations for s in need):
                history += [
                    Message(role="user", content=turn.request),
                    Message(role="assistant", content=turn.response),
                ]
                self._tick(reused=True)
            else:
                if not forced and not self._count_replays:
                    # A scene that never finished gets translated on the way: count it, or
                    # progress would pass the total of the scenes asked for.
                    with self._lock:
                        self._total_scenes += 1
                if not forced:
                    # Resume: ask only for lines still missing. Re-asking the whole scene paid
                    # for it twice and overwrote lines already refined or pronoun-fixed.
                    missing = [s for s in need if s.id not in translations]
                    need = missing or need
                asked = need  # the stored turn names these lines even if a retry sends fewer
                written = False
                while True:
                    try:
                        req, resp = self._translate_scene(
                            conn,
                            ctx,
                            scene,
                            segs,
                            need,
                            translations,
                            utt_by_seg,
                            history,
                            context_hash,
                            forced,
                            written=written,
                        )
                        break
                    except AccountError as exc:
                        if not self._switch_after(self._tls.index, self._tls.route, exc):
                            raise
                    self._begin_scene()
                    self._await_offpeak()
                    if forced:
                        continue  # a forced redo keeps one model per scene: all lines again
                    # Resume on the next model: lines already written stay (paid for).
                    translations = repo.get_translations(conn, [s.id for s in segs])
                    need = [s for s in asked if s.id not in translations]
                    if not need:
                        need, written = asked, True
                history += [
                    Message(role="user", content=req),
                    Message(role="assistant", content=resp),
                ]
                self._tick(reused=False)
            if only_until is not None and scene.id == only_until:
                return

    PREVIOUS_TAIL = 20

    def _previous_tail(
        self, conn: sqlite3.Connection, prev_part: list[repo.SceneRow]
    ) -> list[tuple[int, str, str]]:
        """Last translated lines of the previous part, to carry its voice into a new session.

        Read from the previous part's stored turns, not the current translations: a later fix
        of those lines must not change this session's prefix, or a replay misses the provider
        cache for the whole part (ADR-0005). Hand-edited (locked) lines are the
        exception: the user's choice must carry over, and costs one miss when made. A scene
        without a turn falls back to its translations."""
        turns = repo.get_scene_turns(conn, [sc.id for sc in prev_part])
        done: list[tuple[int, str, str]] = []
        for sc in prev_part:
            segs = repo.list_segments(conn, scene_id=sc.id)
            trs = repo.get_translations(conn, [s.id for s in segs])
            turn = turns.get(sc.id)
            sent = _answer_lines(turn.response) if turn is not None else {}
            for s in segs:
                t = trs.get(s.id)
                if t is not None and (t.human_locked or turn is None):
                    done.append((s.ordinal, s.source_text, t.base_text))
                elif s.ordinal in sent:
                    done.append((s.ordinal, s.source_text, sent[s.ordinal]))
        return done[-self.PREVIOUS_TAIL :]

    def _pairs_for(
        self,
        ctx: _Ctx,
        chapter: repo.ChapterRow,
        segs: list[repo.SegmentRow],
        narrator_id: str | None,
    ) -> str:
        """Pronoun pairs among the characters named in one scene (plus the narrator)."""
        if not segs:
            return ""
        present = ctx.bible.present_characters(" ".join(s.plain_text for s in segs))
        if narrator_id:
            present.add(narrator_id)
        if len(present) < 2:
            return ""
        vol, ch = ctx.volume.ordinal, chapter.ordinal
        edges = ctx.bible.edges_for(
            present, (vol, ch, segs[0].ordinal), (vol, ch, segs[-1].ordinal)
        )
        return render_edges(ctx.bible, edges) if edges else ""

    def _translate_scene(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene: repo.SceneRow,
        segs: list[repo.SegmentRow],
        need: list[repo.SegmentRow],
        translations: dict[int, repo.TranslationRow],
        utt_by_seg: dict[int, list[repo.UtteranceRow]],
        history: list[Message],
        context_hash: str,
        forced: bool,
        *,
        written: bool = False,
    ) -> tuple[str, str]:
        """``written``: every line of ``need`` is already in the DB (an account error hit
        after the last write); only the scene turn is stored, nothing is asked again."""
        locked_count = sum(
            1 for s in segs if s.id in translations and translations[s.id].human_locked
        )
        utt_ids = [
            f"{s.ordinal}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
            for s in need
            for u in utt_by_seg.get(s.id, [])
        ]
        dyn = getattr(self._tls, "scene_dynamic", {}).get(scene.id, "")
        request = prompt.scene_request(
            scene.ordinal,
            [s.ordinal for s in need],
            utt_ids,
            getattr(self._tls, "scene_pairs", {}).get(scene.id, ""),
            dynamic_context=dyn,
        )
        final: dict[int, ParsedLine] = {}
        effective_hash = (
            hashlib.sha256((context_hash + "\x1e" + dyn).encode()).hexdigest()[:24]
            if dyn
            else context_hash
        )
        keys = {
            s.id: repo.cache_key(
                source_text=s.source_text,
                prompt_version=prompt.version_for(
                    prompt.prompt_version(ctx.bible, compact_tags=self.compact_tags), ctx.lang
                ),
                model=self.model,
                context_hash=effective_hash,
            )
            for s in need
        }

        # Cache: only when every needed segment hits, so the session history stays coherent.
        if ctx.use_cache and not forced and need and not written:
            hits = {s.id: repo.cache_get(conn, keys[s.id]) for s in need}
            if all(h is not None for h in hits.values()):
                room = self._note_room(conn, ctx, need[0].chapter_id, {s.id for s in need})
                for s in need:
                    h = hits[s.id]
                    assert h is not None
                    note_text = h.notes
                    if translator_note_of(note_text) is not None:
                        if room > 0:
                            room -= 1
                        else:
                            logger.info(
                                "đoạn %d: bỏ chú thích từ bộ đệm (quá số chú thích của chương)",
                                s.ordinal,
                            )
                            note_text = without_translator_note(note_text)
                    self._write(conn, s, h.text, "cache", note_text, keys[s.id], None)
                    final[s.ordinal] = ParsedLine(h.text)
                with self._lock:
                    self._stats.segments_cached += len(need)
                need = []

        if need and not written:
            final.update(
                self._call_and_repair(conn, ctx, scene, need, request, history, keys, utt_ids)
            )

        # Untranslated lines are left out: never show the model English as its own answer.
        response = _scene_answer(conn, segs)
        with transaction(conn):
            repo.put_scene_turn(
                conn,
                scene_id=scene.id,
                request=request,
                response=response,
                snapshot_hash=ctx.digest,
                model=self.model,
            )
        with self._lock:
            self._stats.scenes += 1
            self._stats.segments_locked += locked_count
        return request, response

    def _call_and_repair(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        request: str,
        history: list[Message],
        keys: dict[int, str],
        utt_ids: list[str],
        depth: int = 0,
    ) -> dict[int, ParsedLine]:
        """Translate ``need`` in batches that fit the output limit; a cut-off reply is halved.

        Batches go out one after another in the same session (each sees the previous answers)
        because the benchmark measured ~2.4 output tokens per source token: a whole 11k-token
        scene would always hit max_tokens and be paid for twice. Halving stays as a safety
        net for a model that loops until max_tokens anyway.
        """
        batches = self._batches(need, utt_ids, ctx.lang)
        if len(batches) > 1:
            return self._sequential(conn, ctx, scene, batches, history, keys, utt_ids, depth)
        try:
            return self._call_once(conn, ctx, scene, need, request, history, keys)
        except TruncatedError as exc:
            logger.warning(
                "cảnh %d: câu trả lời bị cắt ở giới hạn đầu ra (%d đoạn); kết thúc bằng %r",
                scene.id,
                len(need),
                exc.partial_text[-200:],
            )
            if len(need) < 2 or depth >= 2:
                self._fail(conn, need, keys, "bản dịch bị cắt ở giới hạn token")
                return {}
        mid = len(need) // 2
        halves = [need[:mid], need[mid:]]
        return self._sequential(conn, ctx, scene, halves, history, keys, utt_ids, depth + 1)

    def _batches(
        self, need: list[repo.SegmentRow], utt_ids: list[str], lang: str = "en"
    ) -> list[list[repo.SegmentRow]]:
        notes: dict[int, int] = {}
        for u in utt_ids:
            n = int(u.split("#", 1)[0])
            notes[n] = notes.get(n, 0) + 1
        # Reasoning tokens count against max_tokens: a measured run with thinking=low spent 10k of
        # 16k on reasoning and the answer was cut off (paid twice).
        reserve = REASONING_RESERVE.get(self.thinking, 0)
        budget = OUTPUT_BUDGET * self.max_output_tokens
        if reserve:
            budget = max(MIN_BATCH_BUDGET, budget - reserve)
        batches: list[list[repo.SegmentRow]] = [[]]
        used = 0.0
        for s in need:
            est = estimate_output_tokens(s.source_text, notes.get(s.ordinal, 0), lang)
            if batches[-1] and used + est > budget:
                batches.append([])
                used = 0.0
            batches[-1].append(s)
            used += est
        return batches

    def _sequential(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene: repo.SceneRow,
        groups: list[list[repo.SegmentRow]],
        history: list[Message],
        keys: dict[int, str],
        utt_ids: list[str],
        depth: int,
    ) -> dict[int, ParsedLine]:
        out: dict[int, ParsedLine] = {}
        turns = list(history)
        for group in groups:
            ords = {s.ordinal for s in group}
            sub_utts = [u for u in utt_ids if int(u.split("#", 1)[0]) in ords]
            meta = getattr(self._tls, "scene_meta", {}).get(scene.id)
            if meta is not None:
                sub_pairs = self._pairs_for(ctx, meta[0], group, meta[1])
            else:
                sub_pairs = getattr(self._tls, "scene_pairs", {}).get(scene.id, "")
            sub_dyn = (
                render_dynamic_context(ctx.noun_bank, " ".join(s.plain_text for s in group))
                if ctx.noun_bank is not None
                else ""
            )
            sub_req = prompt.scene_request(
                scene.ordinal,
                [s.ordinal for s in group],
                sub_utts,
                sub_pairs,
                dynamic_context=sub_dyn,
            )
            got = self._call_and_repair(
                conn, ctx, scene, group, sub_req, turns, keys, sub_utts, depth
            )
            out.update(got)
            if got:
                answer = "\n".join(
                    f"[{n}] {line.text}" + (f" {line.notes_text()}" if line.notes_text() else "")
                    for n, line in sorted(got.items())
                )
                turns = [
                    *turns,
                    Message(role="user", content=sub_req),
                    Message(role="assistant", content=answer),
                ]
        return out

    def _call_once(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        request: str,
        history: list[Message],
        keys: dict[int, str],
    ) -> dict[int, ParsedLine]:
        by_ord = {s.ordinal: s for s in need}
        messages = [*history, Message(role="user", content=request)]
        index, route = self._pinned()
        entry = route[index]
        runner, model = entry.runner, entry.model
        # Past the route's first entry is a switch the user did not make by hand: flag it.
        origin = "llm" if index == 0 else "fallback"
        # Keyed by model too: after a switch, the next model may well accept this session.
        prefix = hashlib.sha256(
            "\x1e".join([model, *(m.content for m in history[:2])]).encode()
        ).hexdigest()
        with self._lock:
            skip_primary = prefix in self._rejected_prefixes
        rescuer, rescuer_in_route = False, False  # set when a candidate answers a refused scene
        outage = False  # the primary is down/throttled, not refusing this scene
        lost = False  # ...and could not even be reached: the network may be gone
        reason = "đã bị từ chối trước đó trong phiên này"
        reply: str | None = None
        if not skip_primary:
            try:
                reply = self._complete(runner, model, messages, "translate.scene")
                with self._lock:
                    # A scene still pinned to a model the job left must not vouch for the
                    # new one (that would silence its breaker).
                    if self._is_active(index, route):
                        self._primary_ok = True
            except FatalProviderError:
                raise
            except RefusalError:
                reason = "bị từ chối"
            except (TransientError, RateLimitError) as exc:
                # The runner already spent its retries: the provider is down or throttling.
                # A later route model may still answer; otherwise only this scene fails
                # (recorded, so resume retries it) instead of the error dropping the rest of the
                # chapter. Not the breaker: an outage says nothing about the key or model.
                logger.warning("cảnh %d: %s", scene.id, exc)
                reason = f"thất bại sau nhiều lần thử ({exc})"
                outage = True
                lost = isinstance(exc, ConnectionLostError)
            except RequestRejectedError as exc:
                # 400/422: bad request or DeepSeek's input content filter; both repeat for every
                # later scene of this session, so remember the prefix.
                reason = str(exc)
                with self._lock:
                    self._rejected_prefixes.add(prefix)
                self._check_breaker(prefix, exc, index, route)
            except ProviderError as exc:
                logger.warning("cảnh %d: %s", scene.id, exc)
                self._check_breaker(prefix, exc, index, route)
                self._fail(conn, need, keys, str(exc))
                return {}
        if reply is None:
            # Later route models of another family (the same vendor's filter would refuse
            # again; an unknown family counts as different), then the refusal-only fallback.
            with self._lock:  # entries the job already left behind are known dead
                start = max(index, self._active) if route is self._route else index
            candidates = [
                (e.runner, e.model, True)
                for e in route[start + 1 :]
                if not (entry.family and e.family == entry.family)
            ]
            # The legacy `fallback` key means refusals only (ADR-0008): an outage would
            # otherwise bill that vendor for every scene of it. Only the chain the user listed
            # may take over.
            if self.fallback is not None and not outage:
                candidates.append((*self.fallback, False))
            if not candidates:
                if not outage:
                    logger.warning("cảnh %d: %s và chưa cấu hình model dự phòng", scene.id, reason)
                elif self.fallback is not None:
                    logger.warning(
                        "cảnh %d: %s; model dự phòng chỉ nhận cảnh bị từ chối, không nhận lúc mất "
                        "kết nối, và tuyến không còn model nào khác; chạy tiếp sẽ thử lại cảnh này",
                        scene.id,
                        reason,
                    )
                else:
                    logger.warning(
                        "cảnh %d: %s; tuyến không còn model nào khác; chạy tiếp sẽ thử lại "
                        "cảnh này",
                        scene.id,
                        reason,
                    )
                self._fail(conn, need, keys, reason)
                self._count_lost(lost)
                return {}
            origin = "fallback"
            rescuer = True
            with self._lock:
                self._fallback_ids.add(scene.id)  # batches and halves of one scene count once
                self._stats.fallback_scenes = len(self._fallback_ids)
            for runner, model, in_route in candidates:
                rescuer_in_route = in_route
                logger.warning("cảnh %d: %s; chuyển sang %s", scene.id, reason, model)
                try:
                    reply = self._complete(runner, model, messages, "translate.fallback")
                    break
                except AccountError as exc:
                    if in_route:
                        # The active model is healthy; a later route model without credit
                        # only loses this refused scene its chance there.
                        reason = f"model dự phòng {model}: {exc}"
                        continue
                    # The legacy fallback stops the run as before, but must not read as the
                    # active model's account failing (that would switch the route).
                    raise FatalProviderError(str(exc), exc.status) from exc
                except FatalProviderError:
                    raise
                except (RefusalError, ProviderError, TransientError, RateLimitError) as exc:
                    reason = f"model dự phòng: {exc}"
                    lost = lost and isinstance(exc, ConnectionLostError)
            if reply is None:
                self._fail(conn, need, keys, reason)
                self._count_lost(lost)
                return {}
        self._count_lost(False)

        accepted: dict[int, ParsedLine] = {}
        short: dict[int, ParsedLine] = {}
        parsed = parse_output(reply)
        problems = self._accept(parsed, by_ord, accepted, short, by_ord, lang=ctx.lang)
        rounds = 0
        fatal: LLMError | Cancelled | None = None
        # Each round continues the conversation, so the model sees its latest attempt.
        repair_msgs = [*messages, Message(role="assistant", content=reply)]
        while problems and rounds < self.repair_rounds:
            rounds += 1
            repair_msgs.append(Message(role="user", content=prompt.repair_request(problems)))
            try:
                fixed = self._complete(runner, model, repair_msgs, "translate.repair")
            except AccountError as exc:
                if not rescuer:
                    fatal = exc  # the active model's account: write what was accepted, switch
                elif not rescuer_in_route:
                    # The legacy fallback ran dry: stop as before, never switch the route.
                    fatal = FatalProviderError(str(exc), exc.status)
                # A route model rescuing a refused scene: keep what it gave, fail the rest.
                break
            except _ABORT_ERRORS as exc:
                self._abort.set()
                fatal = exc  # write what was already accepted (and paid for) first
                break
            except Cancelled as exc:  # Ctrl-C: the same
                fatal = exc
                break
            except LLMError as exc:
                logger.warning("sửa lỗi cảnh %d thất bại: %s", scene.id, exc)
                break
            repair_msgs.append(Message(role="assistant", content=fixed))
            problems = self._accept(
                parse_output(fixed),
                {n: by_ord[n] for n in problems},
                accepted,
                short,
                by_ord,
                lang=ctx.lang,
            )
        # A line still short after repair is probably just terse: better Vietnamese than English
        # (QA still flags the length). Merged lines are not kept: the next one would print twice.
        soft = [n for n in problems if n in short]
        for n in soft:
            accepted[n] = short[n]
            del problems[n]

        self._limit_translator_notes(conn, ctx, by_ord, accepted)
        flag = "fallback" if origin == "fallback" else None
        for ordinal, line in accepted.items():
            seg = by_ord[ordinal]
            # A soft-accepted line may really be cut off: never serve it from cache later.
            key = "" if ordinal in soft else keys[seg.id]
            self._write(conn, seg, line.text, origin, line.notes_text(), key, flag, model)
        failed = [by_ord[n] for n in problems]
        if failed:
            self._fail(conn, failed, keys, "; ".join(f"[{n}] {m}" for n, m in problems.items()))
        if fatal is not None:
            raise fatal
        return accepted

    def _note_room(
        self, conn: sqlite3.Connection, ctx: _Ctx, chapter_id: int, rewritten: set[int]
    ) -> int:
        if not ctx.bible.translator_notes:
            return 0
        others = [s.id for s in repo.list_segments(conn, chapter_id=chapter_id)]
        # Only lines written now are excluded: a line that failed keeps its stored note (and
        # stale text), so that note still takes a place under the cap.
        stored = repo.get_translations(conn, [i for i in others if i not in rewritten])
        used = sum(1 for t in stored.values() if translator_note_of(t.notes) is not None)
        return max(0, prompt.TRANSLATOR_NOTES_PER_CHAPTER - used)

    def _limit_translator_notes(
        self,
        conn: sqlite3.Connection,
        ctx: _Ctx,
        by_ord: dict[int, repo.SegmentRow],
        accepted: dict[int, ParsedLine],
    ) -> None:
        """Keep the notes the series asked for, at most TRANSLATOR_NOTES_PER_CHAPTER a chapter.

        With notes off nothing is kept, so the stored text is what it was before the option
        (ADR-0019). Over the cap the earliest lines keep theirs: a term is best explained where
        the reader first meets it. Lines being rewritten now do not count their old notes.
        """
        with_note = sorted(o for o, line in accepted.items() if line.tn is not None)
        if not with_note:
            return
        if not ctx.bible.translator_notes:
            for o in with_note:
                accepted[o].tn = None
            return
        room = self._note_room(
            conn, ctx, by_ord[with_note[0]].chapter_id, {by_ord[o].id for o in accepted}
        )
        for o in with_note[room:]:
            logger.info("đoạn %d: bỏ chú thích người dịch (quá số chú thích của chương)", o)
            accepted[o].tn = None

    def _count_lost(self, lost: bool) -> None:
        """Count scenes in a row that reached no model; past the limit, pause the run."""
        with self._lock:
            self._lost_scenes = self._lost_scenes + 1 if lost else 0
            down = self._lost_scenes >= NETWORK_DOWN_SCENES
        if down:
            self._abort.set()
            raise coded(
                NetworkDownError(
                    f"mất mạng: {NETWORK_DOWN_SCENES} cảnh liền nhau không gửi được tới model; "
                    "đã tạm dừng và giữ phần đã dịch, có mạng lại thì chạy tiếp để dịch nốt"
                ),
                "network_down",
                scenes=NETWORK_DOWN_SCENES,
            )

    def _is_active(self, index: int, route: list[RouteEntry]) -> bool:
        """Caller holds ``_lock``: is this pinned entry still the job's active model?"""
        return route is self._route and index == self._active

    def _check_breaker(
        self, prefix: str, exc: ProviderError, index: int, route: list[RouteEntry]
    ) -> None:
        with self._lock:
            if not self._is_active(index, route):
                return  # a stale scene's failure says nothing about the model now in use
            self._primary_failed.add(prefix)
            tripped = not self._primary_ok and len(self._primary_failed) >= PRIMARY_BREAKER
        if tripped:
            raise FatalProviderError(
                f"{self.model} từ chối mọi yêu cầu ({exc}); hãy kiểm tra khóa, tên model và "
                "tham số trước khi trả tiền cho model dự phòng dịch cả cuốn sách",
                exc.status,
            )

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
            if issue is None:
                nxt = batch.get(ordinal + 1)
                lost = None
                if nxt is not None and nxt.ordinal in wanted and nxt.ordinal not in parsed:
                    lost = nxt.source_text
                issue = length_problem(seg.source_text, line.text, missing_next=lost, lang=lang)
            if issue is None:
                accepted[ordinal] = line
            else:
                problems[ordinal] = issue
                if issue == SHORT:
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
            return
        if not wrote:
            logger.info("segment %d keeps its real translation over the dry run's echo", seg.id)
            return
        if origin != "cache":
            with self._lock:
                self._stats.segments_written += 1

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
                    error=redact(error)[:500],  # a vendor reply may quote the key
                )
        with self._lock:
            self._stats.segments_failed += len(segs)

    def _tick(self, *, reused: bool) -> None:
        with self._lock:
            if reused:
                self._stats.scenes_reused += 1
                if not self._count_replays:
                    return
            self._done_scenes += 1
            done, total = self._done_scenes, self._total_scenes
        # The app translates this form (desktop/app/src/lib/progress.ts).
        self.progress(min(done / total, 1.0), f"cảnh {done}/{total}")
