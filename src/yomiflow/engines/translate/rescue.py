"""The last try for lines a run could not translate: each alone, away from its chapter."""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from collections.abc import Sequence

from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import scene_answer
from yomiflow.engines.translate.parse import ParsedLine, parse_output
from yomiflow.engines.translate.run_base import RunBase
from yomiflow.engines.translate.state import ABORT_ERRORS, Ctx, RouteEntry
from yomiflow.engines.translate.window import line_window, utterance_ids
from yomiflow.infra.llm.errors import (
    AccountError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
    NetworkDownError,
    RateLimitError,
    SandboxViolationError,
    TransientError,
)
from yomiflow.infra.llm.runtime import call_place
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)

RESCUE_BATCH = 10  # lines per request: few enough for the model to look at each
# More failed lines than this is a model that does not work, not a few odd lines.
RESCUE_MAX_LINES = 40
RESCUE_MAX_SHARE = 0.05
RESCUE_RADIUS = 6  # neighbours shown on each side


class LineRescuer(RunBase):
    """Asks for the lines a run left without a translation in requests of their own.

    A line that failed twice in its chapter session tends to fail there again: the bad attempt
    stays in view. A short request with only its neighbours, then the other models the user
    chose, gets most of them for a fraction of a replayed chapter.
    """

    def _rescue(self, conn: sqlite3.Connection, ctx: Ctx, total_lines: int) -> None:
        self._begin_scene()  # a route the user picked during the last scenes applies from here
        self._end_scenes()
        with self._lock:
            failed = dict(self._failed)
            entries = [*self._route[self._active :], *self.rescuers]
        if not failed:
            return
        if len(failed) > max(RESCUE_MAX_LINES, total_lines * RESCUE_MAX_SHARE):
            logger.warning(
                "%d đoạn lỗi là quá nhiều để dịch riêng từng câu; để nguyên cho lượt chạy sau",
                len(failed),
            )
            return
        ladder: list[RouteEntry] = []
        for e in entries:  # the first of a name stays: the one in use, not a spare like it
            if e.label not in {x.label for x in ladder}:
                ladder.append(e)
        by_scene: dict[int, list[int]] = defaultdict(list)
        for seg_id, scene_id in sorted(failed.items()):
            by_scene[scene_id].append(seg_id)
        for n, (scene_id, ids) in enumerate(by_scene.items(), start=1):
            # The app translates this form (desktop/app/src/lib/jobs/progress.ts).
            self.progress(0.99, f"dịch riêng câu lỗi {n}/{len(by_scene)}")
            scene = repo.get_scene(conn, scene_id)
            size = 1 if ctx.plan else RESCUE_BATCH
            for start in range(0, len(ids), size):
                with call_place(scene.chapter_id, scene_id):
                    self._rescue_lines(conn, ctx, scene, ids[start : start + size], ladder)
            self._complete_turn(conn, scene_id)

    def _rescue_lines(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        scene: repo.SceneRow,
        ids: Sequence[int],
        ladder: list[RouteEntry],
    ) -> None:
        """Try ``ladder`` in order; a model that is out of service leaves it for good."""
        segs = repo.list_segments(conn, scene_id=scene.id)
        stored = repo.get_translations(conn, list(ids))
        locked = {i for i, t in stored.items() if t.human_locked}
        for seg_id in locked:  # typed by the user while the run went on
            self._not_failed(seg_id)
        left = {s.ordinal: s for s in segs if s.id in ids and s.id not in locked}
        reasons = dict.fromkeys(left, "chưa có bản dịch hợp lệ")
        with self._lock:
            in_use = self._route[self._active]
        for entry in list(ladder):
            if not left:
                return
            if self.cancel.is_set():
                raise Cancelled
            self._await_offpeak(entry)
            if ctx.plan:
                body = ctx.plan.window(
                    repo.get_chapter(conn, scene.chapter_id), list(left.values()), self.session_cap
                )
                messages = [
                    Message(role="system", content=ctx.system),
                    Message(role="user", content=body),
                    Message(role="assistant", content=prompt.ACK),
                    Message(
                        role="user",
                        content=prompt.scene_request(
                            scene.ordinal, list(left), utterance_ids(conn, list(left.values()))
                        ),
                    ),
                ]
            else:
                messages = [
                    Message(role="system", content=ctx.system),
                    Message(role="user", content=self._rescue_ask(conn, ctx, scene, segs, reasons)),
                ]
            try:
                reply = self._complete(entry.runner, entry.model, messages, "translate.rescue")
            except AccountError as exc:
                logger.warning("dịch riêng câu lỗi: bỏ %s: %s", entry.label, exc)
                ladder.remove(entry)
                continue
            except ABORT_ERRORS as exc:
                # The model that translated the book stops the run as anywhere else. A spare one
                # may be misspelled or gone, and that is no reason to lose the book over a line.
                gone = isinstance(exc, FatalProviderError | MissingAPIKeyError)
                ends = isinstance(exc, NetworkDownError | SandboxViolationError)
                if entry is in_use or ends or not gone:
                    raise
                logger.warning("dịch riêng câu lỗi: bỏ %s: %s", entry.label, exc)
                ladder.remove(entry)
                continue
            except (TransientError, RateLimitError) as exc:
                # Its retries are spent already: do not wait for them again at every scene.
                logger.warning("dịch riêng câu lỗi: %s không trả lời: %s", entry.label, exc)
                ladder.remove(entry)
                continue
            except LLMError as exc:
                logger.warning("dịch riêng câu lỗi bằng %s thất bại: %s", entry.label, exc)
                continue
            accepted: dict[int, ParsedLine] = {}
            short: dict[int, ParsedLine] = {}
            problems = self._accept(
                ctx.plan.parse(reply) if ctx.plan else parse_output(reply),
                left,
                accepted,
                short,
                left,
                lang=ctx.lang,
            )
            if problems:
                entry.runner.keep_bad_reply(
                    "translate.rescue",
                    entry.model,
                    "; ".join(f"[{n}] {m}" for n, m in sorted(problems.items()))[:1000],
                    reply,
                )
            for o, line in short.items():  # terse, as the first pass takes it (QA flags it)
                accepted[o] = line
                del problems[o]
            reasons = problems
            own = entry.model == self.model
            for o, line in accepted.items():
                line.tn = None  # the chapter's notes were counted without this line
                self._write(
                    conn,
                    left.pop(o),
                    line.text,
                    "llm" if own else "fallback",
                    line.notes_text(),
                    "",  # answers another request than the scene's: never served from the cache
                    None if own else "fallback",
                    entry.model,
                )
            with self._lock:
                self._stats.segments_rescued += len(accepted)
        if left:
            why = "; ".join(f"[{o}] {reasons[o]}" for o in sorted(left))
            self._fail(conn, list(left.values()), {}, why)

    @staticmethod
    def _rescue_ask(
        conn: sqlite3.Connection,
        ctx: Ctx,
        scene: repo.SceneRow,
        segs: list[repo.SegmentRow],
        problems: dict[int, str],
    ) -> str:
        asked = [s for s in segs if s.ordinal in problems]
        window = line_window(conn, ctx, scene, segs, [s.id for s in asked], RESCUE_RADIUS)
        lines: list[tuple[int, str, str | None]] = []
        for s in window.segs:
            tr = None if s.ordinal in problems else window.translations.get(s.id)
            lines.append((s.ordinal, s.source_text, tr.base_text if tr is not None else None))
        return prompt.rescue_request(
            title=window.chapter.title,
            bible=ctx.bible,
            edges=window.edges,
            lines=lines,
            problems=problems,
            utterances=utterance_ids(conn, asked),
            lang=ctx.lang,
        )

    @staticmethod
    def _complete_turn(conn: sqlite3.Connection, scene_id: int) -> None:
        """Give a scene that got no answer in its session the one it has now, so later passes
        can replay it. Any other turn stays exactly as it was sent (ADR-0005)."""
        turn = repo.get_scene_turns(conn, [scene_id]).get(scene_id)
        if turn is None or turn.response.strip():
            return
        answer = scene_answer(conn, repo.list_segments(conn, scene_id=scene_id))
        if answer.strip():
            with transaction(conn):
                repo.put_scene_turn(
                    conn,
                    scene_id=scene_id,
                    request=turn.request,
                    response=answer,
                    snapshot_hash=turn.snapshot_hash,
                    model=turn.model,
                )
