"""Translate picked lines of a scene again, inside its session or alone."""

from __future__ import annotations

import logging
import sqlite3

from yomiflow.engines.lines import (
    parse_notes,
)
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import (
    merge_notes,
)
from yomiflow.engines.translate.parse import (
    ParsedLine,
    parse_output,
)
from yomiflow.engines.translate.run_base import RunBase
from yomiflow.engines.translate.state import (
    Ctx,
)
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction

logger = logging.getLogger(__name__)


class LineFixer(RunBase):
    """Redoes lines with a QA finding or picked by the user."""

    def _fix_scene_standalone(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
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
            notes = merge_notes(trs[seg.id].notes, line)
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

    def _fix_scene(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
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
            notes = merge_notes(current[seg.id].notes, line)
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
