"""Refine and self-review of one scene: ask the editor model, keep only edits that pass."""

from __future__ import annotations

import logging
import sqlite3

from yomiflow.content.bible.model import (
    Character,
    Edge,
)
from yomiflow.engines.lines import (
    check_line,
    parse_notes,
)
from yomiflow.engines.qa import leftovers, line_checks, volume_checks
from yomiflow.engines.translate import prompt, rules
from yomiflow.engines.translate.answers import (
    draft_hash,
    mark_refined,
    merge_notes,
    scene_answer,
)
from yomiflow.engines.translate.budget import (
    estimate_source_tokens,
)
from yomiflow.engines.translate.parse import (
    SHORT,
    ParsedLine,
    length_problem,
    parse_output,
    parse_unresolved,
    polish,
    refine_problem,
)
from yomiflow.engines.translate.run_base import RunBase
from yomiflow.engines.translate.state import Ctx, RefinePolicy
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import call_place
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)


class SceneEditor(RunBase):
    """Improves lines that are already translated."""

    def _should_refine_scene(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        chapter: repo.ChapterRow,
        scene_id: int,
        segs: list[repo.SegmentRow],
        hints: dict[int, list[str]],
        policy: RefinePolicy,
    ) -> bool:
        """Conditional gating for refine passes (CONTEXTROUTER pattern, opt-in via policy)."""
        if policy == "all":
            return True
        found = [s.id for s in segs if s.id in hints]
        if policy == "findings":  # on a line that may be edited: the editor sees no other
            return bool(repo.editable(repo.get_translations(conn, found)))
        if found:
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

    def _refine_scene(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        chapter: repo.ChapterRow,
        scene: repo.SceneRow,
        sys_msg: Message,
        narrator: object,
        qa_by_seg: dict[int, list[str]],
        tag: str,
        before: str | None = None,
    ) -> None:
        """``before``: the tag of an earlier pass that has read this text as it is now."""
        segs = repo.list_segments(conn, scene_id=scene.id)
        if not segs:
            self._tick(reused=True)
            return
        trs = repo.get_translations(conn, [s.id for s in segs])
        locked = sum(1 for s in segs if s.id in trs and trs[s.id].human_locked)
        with self._lock:
            self._stats.segments_locked += locked
        may_edit = repo.editable(trs)
        targets = [s for s in segs if s.id in may_edit]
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
        draft = draft_hash(conn, scene.id)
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
            if before is not None and (now := draft_hash(conn, scene.id)) != draft:
                # At once, not at the end: a later batch may fail or be stopped.
                self._mark_refined(conn, ctx, scene, before)
                draft = now
        if scene_ok:
            self._mark_refined(conn, ctx, scene, tag)
            with self._lock:
                self._stats.scenes += 1
        self._tick(reused=False)

    def _mark_refined(
        self, conn: sqlite3.Connection, ctx: Ctx, scene: repo.SceneRow, tag: str
    ) -> None:
        """Checkpoint: the pass kept under ``tag`` has read the scene's present text."""
        with transaction(conn):
            mark_refined(conn, ctx.volume.id, scene.id, draft_hash(conn, scene.id), tag)

    def _editor_call(
        self,
        ctx: Ctx,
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
            with call_place(chapter.id, scene.id):  # each batch is stored by itself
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
        ctx: Ctx,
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
        ctx: Ctx,
        chapter: repo.ChapterRow,
        by_ord: dict[int, repo.SegmentRow],
        trs: dict[int, repo.TranslationRow],
        parsed: dict[int, ParsedLine],
    ) -> bool:
        """Write the editor's lines that pass every guard; True when a line was refused.

        A line is refused when its placeholders break, it lost text, or it adds a QA warning
        the draft did not have (a lost quote, merged utterances, a pronoun slip).
        """
        segs = [by_ord[o] for o in parsed if o in by_ord]
        utts: dict[int, list[repo.UtteranceRow]] = {}
        for u in repo.list_utterances(conn, [s.id for s in segs]):
            utts.setdefault(u.segment_id, []).append(u)
        allowed = leftovers.allowed_words(ctx.bible)
        refused = False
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
            new_notes = merge_notes(old_tr.notes, line)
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
                refused = True
                continue
            if repo.nfc(new_text) == old_base and new_notes == old_tr.notes:
                continue
            if self._write(conn, seg, new_text, "llm", new_notes, "", None, fixing=True):
                with self._lock:
                    self._stats.edits_accepted += 1
        return refused

    def _review_scene(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        chapter: repo.ChapterRow,
        scene: repo.SceneRow,
        segs: list[repo.SegmentRow],
        need: list[repo.SegmentRow],
        talk: list[Message],
        current: str,
        passed: list[str],
    ) -> None:
        """Proofread one scene (diff-only) in the part's review conversation.

        ``talk`` grows by this question and its answer, so the next scene sends only itself: a
        subscription agent cannot be handed answers it never gave, which replaying the
        translation session needs (ADR-0006). ``current`` is the scene as the book has it now;
        ``passed`` are the scenes before it as they ended up, where the conversation does not
        show that: not asked about, or an edit was refused."""
        assert ctx.review is not None
        if self.cancel.is_set() or self._abort.is_set():
            raise Cancelled
        self._await_offpeak()
        hints_by_seg = ctx.review.get(scene.id, {})
        ask = prompt.self_review_request(
            [s.ordinal for s in need],
            {s.ordinal: hints_by_seg[s.id] for s in need if s.id in hints_by_seg},
            lang=ctx.lang,
            draft=current,
            pairs=self._tls.scene_pairs.get(scene.id, ""),
            passed=passed,
            dynamic_context=self._tls.scene_dynamic.get(scene.id, ""),
        )
        messages = [*talk, Message(role="user", content=ask)]
        ok = True
        try:
            reply = self._complete(self.runner, self.model, messages, "translate.review")
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise  # every later scene would fail the same way; the job must say so
        except LLMError as exc:
            logger.warning("tự soát cảnh %d thất bại: %s", scene.id, exc)
            passed.append(current)
            ok = False
        else:
            talk += [messages[-1], Message(role="assistant", content=reply)]
            passed.clear()
            trs = repo.get_translations(conn, [s.id for s in need])
            by_ord = {s.ordinal: s for s in need}
            self._record_unresolved(conn, ctx, by_ord, trs, reply)
            if self._apply_edits(conn, ctx, chapter, by_ord, trs, parse_output(reply)):
                passed.append(scene_answer(conn, segs))
        if ok:
            self._mark_refined(conn, ctx, scene, ctx.review_tag)
            with self._lock:
                self._stats.scenes += 1
        self._tick(reused=False)
