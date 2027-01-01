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
import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Callable, Sequence

from yomiflow.content.bible.model import (
    NounBank,
    render_dynamic_context,
)
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import (
    draft_hash,
    refined_drafts,
    scene_answer,
)
from yomiflow.engines.translate.budget import (
    group_parts,
)
from yomiflow.engines.translate.core_v2 import VERSION, ChapterSession, CorePlan
from yomiflow.engines.translate.fix import LineFixer
from yomiflow.engines.translate.refine import SceneEditor
from yomiflow.engines.translate.rescue import LineRescuer
from yomiflow.engines.translate.scene import SceneTranslator
from yomiflow.engines.translate.state import (
    ABORT_ERRORS,
    BIBLE_REDO_EVENT,
    SAVE_ERRORS,
    Ctx,
    FixMode,
    RefineMode,
    RefinePolicy,
    RunStats,
)
from yomiflow.engines.translate.window import who_is_there
from yomiflow.infra.llm.errors import (
    AccountError,
)
from yomiflow.infra.llm.runtime import call_place
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import is_disk_full
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)


STANDALONE_PRONOUN_FIX_LIMIT = 12


def _exchange(request: str, answer: str) -> list[Message]:
    """A scene's turn in the session. One that got no line at all is left out: some vendors
    refuse an empty message, and every later scene of the chapter would fail with it."""
    if not answer.strip():
        return []
    return [Message(role="user", content=request), Message(role="assistant", content=answer)]


class Translator(SceneTranslator, SceneEditor, LineFixer, LineRescuer):
    """Runs Phase 2 over a volume: chapters in parallel, scenes of a session in order."""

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
            if self.core_v2:
                ctx.plan = CorePlan(conn, ctx.volume, ctx.bible)
                ctx.system = prompt.system_prompt(
                    ctx.bible, ctx.lang, noun_bank=NounBank(), compact_tags=self.compact_tags
                )
                if self.concurrency > 1:
                    weights = ctx.plan.weights
                    chapters.sort(key=lambda c: -weights.get(c.id, 0))
            repo.set_volume_status(conn, volume_id, "translating")
            self._total_scenes = max(1, sum(len(repo.list_scenes(conn, c.id)) for c in chapters))
        self._run_chapters(ctx, [c.id for c in chapters])
        self._retry_outages(ctx)
        with open_db(self.db_path) as conn:
            lines = sum(len(repo.list_segments(conn, chapter_id=c.id)) for c in chapters)
            self._rescue(conn, ctx, lines)
            self._finish_volume(conn, volume_id)
        return self._stats

    def _retry_outages(self, ctx: Ctx) -> None:
        """One more pass over the chapters that lost a scene while the model was out of reach.
        A run it never answered is not asked again: that would only wait out every retry."""
        with self._lock:
            chapters = sorted(self._outage_chapters)
            self._outage_chapters.clear()
        if not chapters or not self._stats.segments_written:
            return
        logger.info("dịch lại các cảnh lỡ vì model không trả lời ở %d chương", len(chapters))
        with open_db(self.db_path) as conn:
            self._total_scenes += sum(len(repo.list_scenes(conn, c)) for c in chapters)
        self._run_chapters(ctx, chapters)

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
        preview: list[str] | None = None,
        standalone: bool = False,
    ) -> RunStats:
        """Ask some lines again inside their replayed scene session (or standalone ±2 window
        when ``standalone=True`` and ``mode='pronoun'``); ``problems`` maps segment id → reasons.
        ``pronoun``: change only the address terms; ``redo``: translate again."""
        with open_db(self.db_path) as conn:
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            ctx.fix_mode = mode
            ctx.preview = preview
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

    def _on_route[**P](self, step: Callable[P, None], *args: P.args, **kwargs: P.kwargs) -> None:
        """Run ``step``, again on the route's next model when one's account is used up. For a
        step whose only request comes before everything it writes."""
        while True:
            try:
                return step(*args, **kwargs)
            except AccountError as exc:
                if not self._switch_after(self._tls.index, self._tls.route, exc):
                    raise
            self._begin_scene()
            self._await_offpeak()

    def _fix_pronouns_standalone(self, ctx: Ctx, fix: dict[int, dict[int, list[str]]]) -> None:
        """Compact ±2-line window pronoun fix per scene (falls back to session replay when a
        scene has more than ``STANDALONE_PRONOUN_FIX_LIMIT`` flagged lines)."""
        replay_fix = {k: v for k, v in fix.items() if len(v) > STANDALONE_PRONOUN_FIX_LIMIT}
        sys_msg = Message(
            role="system", content=prompt.pronoun_fix_system_prompt(ctx.bible, ctx.lang)
        )

        def fix_one(scene_id: int) -> None:
            if self.cancel.is_set() or self._abort.is_set():
                return
            try:
                self._await_offpeak()
                self._begin_scene()
                with open_db(self.db_path) as conn, call_place(None, scene_id):
                    self._on_route(
                        self._fix_scene_standalone, conn, ctx, scene_id, fix[scene_id], sys_msg
                    )
            except Cancelled:
                return
            except SAVE_ERRORS:
                self._abort.set()
                raise
            finally:
                self._end_scenes()

        self._run_pool(fix_one, [scene_id for scene_id in fix if scene_id not in replay_fix])
        if self.cancel.is_set():
            raise Cancelled  # like the other modes: stopped halfway is not "done"
        if replay_fix:
            ctx.fix = replay_fix
            with open_db(self.db_path) as conn:
                replay_chapters = {repo.get_scene(conn, sc).chapter_id for sc in replay_fix}
            order = {c.id: c.ordinal for c in self._chapters_of(ctx.volume.id)}
            self._run_chapters(ctx, sorted(replay_chapters, key=lambda c: order.get(c, 0)))

    def refine_tag(self, mode: RefineMode, lang: str) -> str:
        """What the checkpoints of such a pass by this model are kept under."""
        base = prompt.REVIEW_VERSION if mode == "session" else prompt.REFINE_PROMPT_VERSION
        return f"{prompt.version_for(base, lang)}@{self.model}@{self.thinking}"

    def refine_volume(
        self,
        volume_id: int,
        *,
        chapter_ids: Sequence[int] | None = None,
        force: bool = False,
        mode: RefineMode = "editor",
        policy: RefinePolicy = "all",
        after: str | None = None,
    ) -> RunStats:
        """Diff-only literary editorial pass over translated, unlocked segments (resumable).

        ``editor``: each scene's EN source + VI draft go to a standalone editor with the
        effective pronoun edges and open QA warnings. ``session``: one conversation per chapter
        part, on the translation's own rules and source, proofreads scene after scene. Either
        way only lines ``[n]`` that need fixing come back, they pass the same guards
        (``_apply_edits``) and scenes are checkpointed. ``policy`` optionally skips clean scenes
        (``all`` by default). ``after`` is the :meth:`refine_tag` of a ``session`` pass this
        ``editor`` pass follows: a scene that pass has read stays read after an edit here, or the
        next run would proofread, and pay for, it again.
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
            # An editor pass over everything may have left a scene before it had its finding.
            tag = self.refine_tag("editor", ctx.lang) + ("+findings" if after else "")
            refined = set() if force else refined_drafts(conn, volume_id, tag)
            proofread = refined_drafts(conn, volume_id, after) if after else set()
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
                    if refined and (sc.id, draft_hash(conn, sc.id)) in refined:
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
                with open_db(self.db_path) as conn, call_place(ch.id, sc.id):
                    before = after if (sc.id, draft_hash(conn, sc.id)) in proofread else None
                    self._refine_scene(conn, ctx, ch, sc, sys_msg, narrator, qa_by_seg, tag, before)
            except Cancelled:
                return
            except SAVE_ERRORS:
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
            tag = self.refine_tag("session", ctx.lang)
            refined = set() if force else refined_drafts(conn, volume_id, tag)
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
                    if refined and (sc.id, draft_hash(conn, sc.id)) in refined:
                        done.add(sc.id)
                        continue
                    segs = repo.list_segments(conn, scene_id=sc.id)
                    trs = repo.get_translations(conn, [s.id for s in segs])
                    by_hand = all(s.id in trs and trs[s.id].human_locked for s in segs)
                    if by_hand or not self._should_refine_scene(
                        conn, ctx, ch, sc.id, segs, hints, policy
                    ):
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

    def retranslate_for_bible(self, volume_id: int, character_ids: set[str]) -> RunStats:
        """Bible fix: redo, in order, every scene where a changed character appears (mode 2).

        Retranslated scenes replace their stored turns, so later scenes of the run see the new
        answers; unaffected scenes keep theirs as sent (ADR-0005). Lines to replace are flagged
        ``stale`` before the first call, so a run that stops early leaves no old text unmarked;
        asked again with the same notebook, it redoes only the scenes it had not finished.
        """
        with open_db(self.db_path) as conn:
            ctx = self._context(conn, volume_id, force=frozenset(), use_cache=False)
            told = repo.narrated_before(conn, volume_id)
            affected: dict[int, int] = {}  # scene id → chapter id, in reading order
            for ch in repo.list_chapters(conn, volume_id):
                lost = any(ch.ordinal in told.get(who, ()) for who in character_ids)
                for sc in repo.list_scenes(conn, ch.id):
                    segs = repo.list_segments(conn, scene_id=sc.id)
                    trs = repo.get_translations(conn, [s.id for s in segs])
                    at = (ctx.volume.ordinal, ch.ordinal)
                    if lost or character_ids & who_is_there(ctx.bible, at, segs, trs.values()):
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
    def _not_redone(conn: sqlite3.Connection, ctx: Ctx, scene_ids: set[int]) -> set[int]:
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

    def _run_chapters(self, ctx: Ctx, chapter_ids: list[int]) -> None:
        errors: list[BaseException] = []

        def work(chapter_id: int) -> None:
            try:
                self._run_chapter(ctx, chapter_id)
            except Cancelled:
                pass
            except ABORT_ERRORS as exc:
                logger.error("chương %d: %s; dừng lượt chạy", chapter_id, exc)
                self._abort.set()
                errors.append(exc)
            except BaseException as exc:  # surfaced after the pool drains
                if isinstance(exc, SAVE_ERRORS):
                    self._abort.set()
                errors.append(exc)
                if not is_disk_full(exc):  # the one message at the end says it all
                    logger.exception("chương %d thất bại", chapter_id)

        self._run_pool(work, chapter_ids)
        if self.cancel.is_set():
            raise Cancelled
        if errors:
            raise errors[0]

    def _run_chapter(self, ctx: Ctx, chapter_id: int, *, only_until: int | None = None) -> None:
        conn = self._conn()
        try:
            chapter = repo.get_chapter(conn, chapter_id)
            scenes = repo.list_scenes(conn, chapter_id)
            if ctx.plan:
                self._tls.scale = 1.0
                self._tls.session = ChapterSession(ctx.lang)
                parts = [[sc] for sc in scenes]
            else:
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
        ctx: Ctx,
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
        if ctx.plan:
            sc = part[0]
            self._tls.scene_chapter = {sc.id: chapter}
            by_seg: dict[int, list[repo.UtteranceRow]] = {}
            for u in repo.list_utterances(conn, [s.id for s in all_segs]):
                by_seg.setdefault(u.segment_id, []).append(u)
            try:
                self._run_scenes(
                    conn,
                    ctx,
                    chapter,
                    part,
                    only_until,
                    seg_by_scene,
                    [],
                    repo.get_scene_turns(conn, [sc.id]),
                    by_seg,
                    "",
                )
            finally:
                self._tls.scene_chapter = {}
                self._end_scenes()
            return
        first, last = all_segs[0].ordinal, all_segs[-1].ordinal
        vol = ctx.volume.ordinal
        present = who_is_there(ctx.bible, (vol, chapter.ordinal), all_segs)
        narrator_id = ctx.bible.narrator_at(vol, chapter.ordinal)
        narrator = ctx.bible.by_id(narrator_id) if narrator_id else None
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
        dyn_map: dict[int, str] = {}
        for sc in part:
            pairs_map[sc.id] = self._pairs_for(ctx, chapter, seg_by_scene[sc.id])
            if ctx.noun_bank is not None:
                sc_text = " ".join(s.plain_text for s in seg_by_scene[sc.id])
                dyn_map[sc.id] = render_dynamic_context(ctx.noun_bank, sc_text)
        self._tls.scene_pairs = pairs_map
        self._tls.scene_chapter = {sc.id: chapter for sc in part}
        self._tls.scene_dynamic = dyn_map
        seen: Counter[str] = Counter()
        repeats: dict[int, int] = {}
        for s in all_segs:
            if seen[s.source_text]:
                repeats[s.id] = seen[s.source_text]
            seen[s.source_text] += 1
        self._tls.repeats = repeats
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
            self._tls.scene_chapter = {}
            self._tls.repeats = {}
            self._tls.scene_dynamic = {}
            self._end_scenes()

    def _run_scenes(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        chapter: repo.ChapterRow,
        part: list[repo.SceneRow],
        only_until: int | None,
        seg_by_scene: dict[int, list[repo.SegmentRow]],
        history: list[Message],
        turns: dict[int, repo.SceneTurnRow],
        utt_by_seg: dict[int, list[repo.UtteranceRow]],
        context_hash: str,
    ) -> None:
        talk = list(history)  # the self-review: one conversation for the whole part
        passed: list[str] = []  # scenes the review conversation does not show as they are
        for scene in part:
            if self.cancel.is_set() or self._abort.is_set():
                raise Cancelled
            self._begin_scene()
            self._await_offpeak()
            segs = seg_by_scene[scene.id]
            translations = repo.settled(repo.get_translations(conn, [s.id for s in segs]))
            locked = {sid for sid, t in translations.items() if t.human_locked}
            need = [s for s in segs if s.id not in locked]
            forced = scene.id in ctx.force
            turn = turns.get(scene.id)
            replay = ctx.fix if ctx.fix is not None else ctx.review
            if replay is not None:
                # Never translate in fix/review mode: a line without a translation stays as it is,
                # and does not keep the lines beside it from being fixed. Only a redo, which
                # is a new translation, takes on a line left behind by an earlier one.
                redo = ctx.fix is not None and ctx.fix_mode == "redo"
                usable = translations if redo else repo.editable(translations)
                ready = [s for s in need if s.id in usable]
                skip = turn is None or (bool(need) and not ready)
                if redo and scene.id in replay:
                    # Asked lines that are not redone: the job must not read "0 lỗi".
                    asked_ids = replay[scene.id]
                    lost = [i for i in asked_ids if skip or i not in translations]
                    with self._lock:
                        self._stats.segments_failed += len(lost)
                if turn is None or skip:
                    if scene.id in replay:
                        logger.warning("cảnh %d chưa dịch xong; bỏ qua bước sửa/soát", scene.id)
                        self._tick(reused=False)
                    if turn is not None:  # later scenes were translated with it in history
                        history += _exchange(turn.request, turn.response)
                    continue
                before = [*history, Message(role="user", content=turn.request)]
                # The scene being worked on is shown as the book has it now (fixes, reviews and
                # hand edits included), so no edit is proposed against an older answer...
                current = scene_answer(conn, segs)
                if ctx.fix is not None:
                    findings = ctx.fix.get(scene.id)
                    if findings:
                        with call_place(chapter.id, scene.id):
                            self._on_route(
                                self._fix_scene,
                                *(conn, ctx, scene, ready, findings, before, current),
                            )
                        self._tick(reused=False)
                elif scene.id in replay:
                    with call_place(chapter.id, scene.id):
                        self._review_scene(
                            conn, ctx, chapter, scene, segs, ready, talk, current, passed
                        )
                elif ctx.review is not None:
                    passed.append(current)
                # ...while later scenes replay the answer exactly as it was sent: that prefix is
                # what the provider cached (ADR-0005).
                history += _exchange(turn.request, turn.response)
                continue
            if turn is not None and not forced and all(s.id in translations for s in need):
                if ctx.plan:
                    self._tls.session = ChapterSession(ctx.lang)
                history += _exchange(turn.request, turn.response)
                self._tick(reused=True)
            else:
                if not forced and not self._count_replays:
                    # A scene that never finished gets translated on the way: count it, or
                    # progress would pass the total of the scenes asked for.
                    with self._lock:
                        self._total_scenes += 1
                written = False
                if not forced:
                    # Resume: ask only for lines still missing. Re-asking the whole scene paid
                    # for it twice and overwrote lines already refined or pronoun-fixed. None
                    # missing: the run ended before the turn was stored, and only that is left.
                    # Storing it says "translated with this notebook", so without a turn a
                    # line that waits for a new translation is missing too.
                    missing = [
                        s
                        for s in need
                        if s.id not in translations
                        or (turn is None and translations[s.id].flag == "stale")
                    ]
                    need, written = missing or need, not missing
                asked = need  # the stored turn names these lines even if a retry sends fewer
                with call_place(chapter.id, scene.id):  # one piece of work on every model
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
                        translations = repo.settled(
                            repo.get_translations(conn, [s.id for s in segs])
                        )
                        need = [s for s in asked if s.id not in translations]
                        if not need:
                            need, written = asked, True
                history += _exchange(req, resp)
                self._tick(reused=False)
            if only_until is not None and scene.id == only_until:
                return

    def _translate_scene(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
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
        """``written``: every line of ``need`` is already in the DB (an account error, or the end
        of an earlier run, hit after the last write); only the scene turn is stored, nothing is
        asked again."""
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
        if ctx.plan and need and not written:
            chapter = self._tls.scene_chapter[scene.id]
            groups = self._batches(
                need, utt_ids, ctx.lang, cuts=ctx.plan.cuts(chapter.ordinal, need)
            )
            for group in groups:
                ords = {s.ordinal for s in group}
                sub = [u for u in utt_ids if int(u.split("#", 1)[0]) in ords]
                ask = prompt.scene_request(scene.ordinal, [s.ordinal for s in group], sub)
                body = ctx.plan.window(chapter, group, self.session_cap)
                session: ChapterSession = self._tls.session
                route = (
                    self.runner.provider.name,
                    self.model,
                    str(self.runner.thinking or self.thinking),
                )
                prefix, ask = session.prepare(ctx.system, body, ask, route, self.session_cap)
                material = json.dumps(
                    [
                        VERSION,
                        ctx.volume.id,
                        ctx.volume.ordinal,
                        route,
                        self.temperature,
                        self.thinking,
                        self.runner.thinking,
                        self.max_output_tokens,
                        chapter.ordinal,
                        [(m.role, m.content) for m in prefix],
                        ask,
                    ],
                    ensure_ascii=False,
                )
                fingerprint = hashlib.sha256(material.encode()).hexdigest()
                self._translate_window(
                    conn, ctx, scene, group, ask, prefix, fingerprint, forced, sub, ""
                )
        elif need and not written:
            self._translate_window(
                conn, ctx, scene, need, request, history, context_hash, forced, utt_ids, dyn
            )

        # Untranslated lines are left out: never show the model English as its own answer.
        response = scene_answer(conn, segs)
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
