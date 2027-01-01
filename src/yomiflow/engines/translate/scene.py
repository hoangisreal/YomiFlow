"""Translate one scene: call, repair, split into batches, fall back, write."""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from dataclasses import dataclass
from itertools import pairwise

from yomiflow.content.bible.model import (
    render_dynamic_context,
    render_edges,
)
from yomiflow.engines.lines import (
    parse_notes,
    translator_note_of,
    without_translator_note,
)
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import (
    answer_lines,
)
from yomiflow.engines.translate.budget import (
    MIN_BATCH_BUDGET,
    OUTPUT_BUDGET,
    REASONING_RESERVE,
    estimate_output_tokens,
)
from yomiflow.engines.translate.core_v2 import native, normalize_ids
from yomiflow.engines.translate.parse import (
    ParsedLine,
    parse_output,
)
from yomiflow.engines.translate.probe import probe_request
from yomiflow.engines.translate.run_base import RunBase
from yomiflow.engines.translate.state import (
    ABORT_ERRORS,
    NETWORK_DOWN_SCENES,
    PRIMARY_BREAKER,
    SILENT_QUOTE,
    SILENT_SCENES,
    Ctx,
    RouteEntry,
)
from yomiflow.engines.translate.window import who_is_there
from yomiflow.infra.llm.errors import (
    AccountError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    NetworkDownError,
    NoModelCallError,
    ProviderError,
    RateLimitError,
    RefusalError,
    RequestRejectedError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.runtime import LLMRunner, StopSignal
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.shared.errors import Cancelled, coded

logger = logging.getLogger(__name__)

NOTES_MIN_MISSING = 4  # fewer lines without a speaker note are not worth a request


@dataclass(frozen=True)
class _Answer:
    """A reply, and who gave it. A rescuer's may hold none of the lines asked for."""

    reply: str
    runner: LLMRunner
    model: str
    origin: str  # as stored with the lines: "llm" or "fallback"
    rescuer: bool = False  # it stood in for the scene's own model
    rescuer_in_route: bool = False  # ...and is one of the chain the user listed


@dataclass(frozen=True)
class _NoAnswer:
    reason: str
    outage: bool = False  # the model is down, throttled or silent, not refusing this scene
    lost: bool = False  # it could not even be reached: the network may be gone
    final: bool = False  # no other model is asked
    retry: ConnectionLostError | RateLimitError | None = None


@dataclass(frozen=True)
class _Lines:
    """What became of the lines asked for once the repair rounds are over."""

    accepted: dict[int, ParsedLine]
    soft: set[int]  # accepted although they look too short
    problems: dict[int, str]  # the rest, and what is wrong with each
    talk: list[Message]
    fatal: LLMError | Cancelled | None  # what ends the run after the good lines are stored


class SceneTranslator(RunBase):
    """Translates the scenes of a chapter session one by one."""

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
            sent = answer_lines(turn.response) if turn is not None else {}
            for s in segs:
                t = trs.get(s.id)
                if t is not None and (t.human_locked or turn is None):
                    done.append((s.ordinal, s.source_text, t.base_text))
                elif s.ordinal in sent:
                    done.append((s.ordinal, s.source_text, sent[s.ordinal]))
        return done[-self.PREVIOUS_TAIL :]

    def _pairs_for(
        self,
        ctx: Ctx,
        chapter: repo.ChapterRow,
        segs: list[repo.SegmentRow],
    ) -> str:
        """Pronoun pairs among the characters named in one scene (plus the narrator)."""
        if not segs:
            return ""
        vol, ch = ctx.volume.ordinal, chapter.ordinal
        present = who_is_there(ctx.bible, (vol, ch), segs)
        if len(present) < 2:
            return ""
        edges = ctx.bible.edges_for(
            present, (vol, ch, segs[0].ordinal), (vol, ch, segs[-1].ordinal)
        )
        return render_edges(ctx.bible, edges) if edges else ""

    def _translate_window(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        request: str,
        history: list[Message],
        context_hash: str,
        forced: bool,
        utt_ids: list[str],
        dyn: str,
    ) -> None:
        effective_hash = (
            hashlib.sha256((context_hash + "\x1e" + dyn).encode()).hexdigest()[:24]
            if dyn
            else context_hash
        )
        # The same words again later on may be another speaker, or mean something else: that line
        # has an answer of its own. The first keeps the key it always had.
        repeats: dict[int, int] = getattr(self._tls, "repeats", {})
        if ctx.plan:
            repeats = {s.id: s.ordinal for s in need}
        keys = {
            s.id: repo.cache_key(
                source_text=s.source_text,
                prompt_version=prompt.version_for(
                    prompt.prompt_version(ctx.bible, compact_tags=self.compact_tags), ctx.lang
                ),
                model=self.model,
                context_hash=effective_hash + (f"#{repeats[s.id]}" if s.id in repeats else ""),
            )
            for s in need
        }

        # Cache: only when every needed segment hits, so the session history stays coherent.
        # A started-over line never comes from it: the cache holds the text it is to replace.
        replaced = any(
            t.flag == repo.RESTART_FLAG
            for t in repo.get_translations(conn, [s.id for s in need]).values()
        )
        if ctx.use_cache and not forced and not replaced and need:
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
                with self._lock:
                    self._stats.segments_cached += len(need)
                need = []

        if need:
            accepted = self._call_and_repair(
                conn, ctx, scene, need, request, history, keys, utt_ids
            )
            if (
                ctx.plan
                and self.runner.provider.name == "agy"
                and len(accepted) == len(need)
                and self._tls.continuation
                and self._tls.continuation[0] == [*history, Message(role="user", content=request)]
            ):
                self._tls.session.accept(history, request, self._tls.continuation[1])

    def _call_and_repair(
        self,
        conn: sqlite3.Connection,
        ctx: Ctx,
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
        batches = [need] if ctx.plan else self._batches(need, utt_ids, ctx.lang)
        if len(batches) > 1:
            return self._sequential(conn, ctx, scene, batches, history, keys, utt_ids, depth)
        try:
            if ctx.plan:
                self._tls.cut_spare = None
                self._tls.produced = 0
                self._tls.latency = 0
            result = self._call_once(conn, ctx, scene, need, request, history, keys)
            if ctx.plan:
                scale = self._tls.scale
                estimate = sum(
                    estimate_output_tokens(s.source_text, lang=ctx.lang) for s in need
                ) + 8 * len(utt_ids)
                slow = self._tls.latency > 90000
                risk = self._tls.produced > 1.15 * estimate or slow or len(result) != len(need)
                self._tls.scale = max(0.4, scale * 0.8) if risk else min(1.0, scale + 0.05)
            return result
        except TruncatedError as exc:
            logger.warning(
                "cảnh %d: câu trả lời bị cắt ở giới hạn đầu ra (%d đoạn, %d ký tự): %s",
                scene.id,
                len(need),
                len(exc.partial_text),  # the text itself is in bad_reply, not in the log
                exc,
            )
            if ctx.plan:
                self._tls.scale = max(0.4, self._tls.scale * 0.6)
                # Only blocks closed by a subsequent numbered line are complete.
                parsed = ctx.plan.parse(exc.partial_text, truncated=True)
                by_ord = {s.ordinal: s for s in need}
                accepted: dict[int, ParsedLine] = {}
                self._accept(parsed, by_ord, accepted, {}, by_ord, lang=ctx.lang)
                self._limit_translator_notes(conn, ctx, by_ord, accepted)
                index, route = self._pinned()
                spare = self._tls.cut_spare
                origin = "fallback" if index or spare else "llm"
                for n, line in accepted.items():
                    self._write(
                        conn,
                        by_ord[n],
                        line.text,
                        origin,
                        line.notes_text(),
                        "",
                        "fallback" if origin == "fallback" else None,
                        spare or route[index].model,
                    )
                if accepted:
                    left = [s for s in need if s.ordinal not in accepted]
                    if left and depth < 2:
                        accepted.update(
                            self._sequential(
                                conn, ctx, scene, [left], history, keys, utt_ids, depth + 1
                            )
                        )
                    elif left:
                        self._fail(conn, left, keys, "bản dịch bị cắt ở giới hạn token")
                    return accepted
            if len(need) < 2 or depth >= 2:
                self._fail(conn, need, keys, "bản dịch bị cắt ở giới hạn token")
                return {}
        mid = len(need) // 2
        halves = [need[:mid], need[mid:]]
        return self._sequential(conn, ctx, scene, halves, history, keys, utt_ids, depth + 1)

    def _batches(
        self,
        need: list[repo.SegmentRow],
        utt_ids: list[str],
        lang: str = "en",
        *,
        cuts: set[int] | None = None,
    ) -> list[list[repo.SegmentRow]]:
        notes: dict[int, int] = {}
        for u in utt_ids:
            n = int(u.split("#", 1)[0])
            notes[n] = notes.get(n, 0) + 1
        # Reasoning tokens count against max_tokens: a measured run with thinking=low spent 10k of
        # 16k on reasoning and the answer was cut off (paid twice).
        reserve = REASONING_RESERVE.get(self.runner.thinking or self.thinking, 0)
        budget = OUTPUT_BUDGET * self.max_output_tokens
        if reserve:
            budget = max(MIN_BATCH_BUDGET, budget - reserve)
        if cuts is not None:
            costs = []
            previous = 0
            for s in need:
                cost = estimate_output_tokens(s.source_text, notes.get(s.ordinal, 0), lang)
                cost += 2 * s.source_text.count("<t")
                costs.append((cost, any(previous < n <= s.ordinal for n in cuts)))
                previous = s.ordinal
            limit = min(
                self.max_output_tokens * OUTPUT_BUDGET,
                budget * getattr(self._tls, "scale", 1.0),
                self.session_cap * 2.4,
            )
            ends = [0, *native().batches(costs, limit), len(need)]
            return [need[a:b] for a, b in pairwise(ends)]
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
        ctx: Ctx,
        scene: repo.SceneRow,
        groups: list[list[repo.SegmentRow]],
        history: list[Message],
        keys: dict[int, str],
        utt_ids: list[str],
        depth: int,
    ) -> dict[int, ParsedLine]:
        out: dict[int, ParsedLine] = {}
        turns = list(history)
        if ctx.plan:
            # These retries see a different question; never populate the parent's cache.
            keys = dict.fromkeys(keys, "")
        for group in groups:
            ords = {s.ordinal for s in group}
            sub_utts = [u for u in utt_ids if int(u.split("#", 1)[0]) in ords]
            chapter = getattr(self._tls, "scene_chapter", {}).get(scene.id)
            if ctx.plan:
                sub_pairs = ""
            elif chapter is not None:
                sub_pairs = self._pairs_for(ctx, chapter, group)
            else:
                sub_pairs = getattr(self._tls, "scene_pairs", {}).get(scene.id, "")
            sub_dyn = (
                render_dynamic_context(ctx.noun_bank, " ".join(s.plain_text for s in group))
                if ctx.noun_bank is not None and not ctx.plan
                else ""
            )
            sub_req = prompt.scene_request(
                scene.ordinal,
                [s.ordinal for s in group],
                sub_utts,
                sub_pairs,
                dynamic_context=sub_dyn,
            )
            if ctx.plan and self.runner.provider.name == "agy":
                assert chapter is not None
                turns = history[:1]
                sub_req = ctx.plan.window(chapter, group, self.session_cap) + "\n\n" + sub_req
            got = self._call_and_repair(
                conn, ctx, scene, group, sub_req, turns, keys, sub_utts, depth
            )
            out.update(got)
            if got and not (ctx.plan and self.runner.provider.name == "agy"):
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
        ctx: Ctx,
        scene: repo.SceneRow,
        need: list[repo.SegmentRow],
        request: str,
        history: list[Message],
        keys: dict[int, str],
    ) -> dict[int, ParsedLine]:
        """Ask for the lines of ``need`` once, repair what is wrong and store what is good."""
        by_ord = {s.ordinal: s for s in need}
        messages = [*history, Message(role="user", content=request)]
        index, route = self._pinned()
        got = self._ask_pinned(scene, messages, by_ord, index, route)
        if isinstance(got, _NoAnswer) and not got.final:
            got = self._ask_rescuers(scene, messages, index, route, got)
        if isinstance(got, _NoAnswer):
            # Let configured spares answer first. Only a checkpointed caller can wait
            # and retry without marking this scene failed or dropping the next one.
            if got.retry and isinstance(self.cancel, StopSignal) and self.cancel.resumable:
                self._abort.set()
                raise got.retry
            self._fail(conn, need, keys, got.reason)
            if not got.final:
                self._note_outage(scene, got.outage)
                self._count_lost(got.lost)
            return {}
        self._count_lost(False)

        lines = self._accept_and_repair(ctx, scene, messages, by_ord, got)
        accepted, fatal = lines.accepted, lines.fatal
        # The compact format lets the model leave notes out while two people take turns.
        # After a repair request that failed, the model is not asked for anything more.
        answered = lines.talk[-1].role == "assistant"
        if fatal is None and answered and self.repair_rounds > 0 and not self.compact_tags:
            fatal = self._ask_notes(
                conn, scene, got.runner, got.model, lines.talk, by_ord, accepted
            )
        self._limit_translator_notes(conn, ctx, by_ord, accepted)
        flag = "fallback" if got.origin == "fallback" else None
        for ordinal, line in accepted.items():
            seg = by_ord[ordinal]
            # A soft-accepted line may really be cut off: never serve it from cache later.
            key = "" if ordinal in lines.soft else keys[seg.id]
            self._write(conn, seg, line.text, got.origin, line.notes_text(), key, flag, got.model)
        failed = [by_ord[n] for n in lines.problems]
        # After a stop these lines are missing, not failed: it took the turns they had left.
        if failed and not isinstance(lines.fatal, Cancelled):
            why = "; ".join(f"[{n}] {m}" for n, m in lines.problems.items())
            self._fail(conn, failed, keys, why)
        if fatal is not None:
            raise fatal
        return accepted

    def _ask_pinned(
        self,
        scene: repo.SceneRow,
        messages: list[Message],
        by_ord: dict[int, repo.SegmentRow],
        index: int,
        route: list[RouteEntry],
    ) -> _Answer | _NoAnswer:
        """The scene's own model: its reply holds at least one of the lines asked for."""
        runner, model = route[index].runner, route[index].model
        # Keyed by model too: after a switch, the next model may well accept this session.
        scope = messages if self.core_v2 else messages[:-1][:2]
        prefix = hashlib.sha256(
            "\x1e".join([model, *(m.content for m in scope)]).encode()
        ).hexdigest()
        with self._lock:
            if prefix in self._rejected_prefixes:
                return _NoAnswer("đã bị từ chối trước đó trong phiên này")
        try:
            reply = self._complete(runner, model, messages, "translate.scene")
            with self._lock:
                # A scene still pinned to a model the job left must not vouch for the
                # new one (that would silence its breaker).
                if self._is_active(index, route):
                    self._primary_ok = True
            if not by_ord.keys().isdisjoint(
                parse_output(normalize_ids(reply) if self.core_v2 else reply)
            ):
                return self._answered(reply, index, route)
            runner.keep_bad_reply(
                "translate.scene", model, "không có dòng [n] nào được yêu cầu", reply
            )
            again = self._remind(runner, model, messages, reply, by_ord)
            if again is not None:
                return self._answered(again, index, route)
            notice = reply
        except FatalProviderError:
            raise
        except RefusalError:
            return _NoAnswer("bị từ chối")
        except NoModelCallError as exc:
            notice = exc.notice
        except (TransientError, RateLimitError) as exc:
            # The runner already spent its retries: the provider is down or throttling.
            # A later route model may still answer; otherwise only this scene fails
            # (recorded, so resume retries it) instead of the error dropping the rest of the
            # chapter. Not the breaker: an outage says nothing about the key or model.
            logger.warning("cảnh %d: %s", scene.id, exc)
            return _NoAnswer(
                f"thất bại sau nhiều lần thử ({exc})",
                outage=True,
                lost=isinstance(exc, ConnectionLostError),
                retry=exc if isinstance(exc, ConnectionLostError | RateLimitError) else None,
            )
        except RequestRejectedError as exc:
            # 400/422: bad request or DeepSeek's input content filter; both repeat for every
            # later scene of this session, so remember the prefix.
            with self._lock:
                self._rejected_prefixes.add(prefix)
            self._check_breaker(prefix, exc, index, route)
            return _NoAnswer(str(exc))
        except ProviderError as exc:
            logger.warning("cảnh %d: %s", scene.id, exc)
            self._check_breaker(prefix, exc, index, route)
            return _NoAnswer(str(exc), final=True)
        quote = " ".join(notice.split())
        if len(quote) > SILENT_QUOTE:
            quote = quote[:SILENT_QUOTE] + "…"
        self._check_silent(scene.id, quote, runner, index, route)
        # Like an outage: the user's own route may take the scene, the refusal-only
        # fallback may not.
        return _NoAnswer(f"model không dịch câu nào, chỉ nói: “{quote}”", outage=True)

    def _answered(self, reply: str, index: int, route: list[RouteEntry]) -> _Answer:
        with self._lock:
            if self._is_active(index, route):
                self._silent_scenes.clear()
        # Past the route's first entry is a switch the user did not make by hand: flag it.
        origin = "llm" if index == 0 else "fallback"
        return _Answer(reply, route[index].runner, route[index].model, origin)

    def _ask_rescuers(
        self,
        scene: repo.SceneRow,
        messages: list[Message],
        index: int,
        route: list[RouteEntry],
        why: _NoAnswer,
    ) -> _Answer | _NoAnswer:
        """Another model for a scene its own did not translate, for the reason ``why``."""
        # Later route models of another family (the same vendor's filter would refuse
        # again; an unknown family counts as different), then the refusal-only fallback.
        family = route[index].family
        with self._lock:  # entries the job already left behind are known dead
            start = max(index, self._active) if route is self._route else index
        candidates = [
            (e.runner, e.model, True)
            for e in route[start + 1 :]
            if not (family and e.family == family)
        ]
        # The legacy `fallback` key means refusals only (ADR-0008): an outage would
        # otherwise bill that vendor for every scene of it. Only the chain the user listed
        # may take over.
        if self.fallback is not None and not why.outage:
            candidates.append((*self.fallback, False))
        # Each model once: it would refuse again, as would the one that just did.
        once: dict[tuple[str, str], tuple[LLMRunner, str, bool]] = {}
        for spare in candidates:
            once.setdefault((spare[0].provider.name, spare[1]), spare)
        once.pop((route[index].runner.provider.name, route[index].model), None)
        candidates = list(once.values())
        if not candidates:
            if not why.outage:
                text = "cảnh %d: %s và chưa cấu hình model dự phòng"
            elif self.fallback is not None:
                text = (
                    "cảnh %d: %s; model dự phòng chỉ nhận cảnh bị từ chối, không nhận lúc mất "
                    "kết nối, và tuyến không còn model nào khác; chạy tiếp sẽ thử lại cảnh này"
                )
            else:
                text = "cảnh %d: %s; tuyến không còn model nào khác; chạy tiếp sẽ thử lại cảnh này"
            logger.warning(text, scene.id, why.reason)
            return why
        with self._lock:
            self._fallback_ids.add(scene.id)  # batches and halves of one scene count once
            self._stats.fallback_scenes = len(self._fallback_ids)
        reason, lost = why.reason, why.lost
        for runner, model, in_route in candidates:
            logger.warning("cảnh %d: %s; chuyển sang %s", scene.id, reason, model)
            try:
                reply = self._complete(runner, model, messages, "translate.fallback")
            except TruncatedError:
                self._tls.cut_spare = model
                raise
            except AccountError as exc:
                if not in_route:
                    # The legacy fallback stops the run as before, but must not read as the
                    # active model's account failing (that would switch the route).
                    raise FatalProviderError(str(exc), exc.status) from exc
                # The active model is healthy; a later route model without credit
                # only loses this refused scene its chance there.
                reason = f"model dự phòng {model}: {exc}"
            except FatalProviderError:
                raise
            except (RefusalError, ProviderError, TransientError, RateLimitError) as exc:
                reason = f"model dự phòng: {exc}"
                lost = lost and isinstance(exc, ConnectionLostError)
            else:
                return _Answer(
                    reply, runner, model, "fallback", rescuer=True, rescuer_in_route=in_route
                )
        return _NoAnswer(reason, outage=why.outage, lost=lost, retry=why.retry)

    def _accept_and_repair(
        self,
        ctx: Ctx,
        scene: repo.SceneRow,
        messages: list[Message],
        by_ord: dict[int, repo.SegmentRow],
        got: _Answer,
    ) -> _Lines:
        """The good lines of the answer, after asking again for those that are not."""
        accepted: dict[int, ParsedLine] = {}
        short: dict[int, ParsedLine] = {}
        problems = self._accept(
            ctx.plan.parse(got.reply) if ctx.plan else parse_output(got.reply),
            by_ord,
            accepted,
            short,
            by_ord,
            lang=ctx.lang,
        )
        if problems:
            self._keep_bad(got.runner, got.model, problems, got.reply, rescuer=got.rescuer)
        fatal: LLMError | Cancelled | None = None
        # Each round continues the conversation, so the model sees its latest attempt.
        talk = [*messages, Message(role="assistant", content=got.reply)]
        rounds = 0
        while problems and rounds < self.repair_rounds:
            rounds += 1
            talk.append(Message(role="user", content=prompt.repair_request(problems)))
            try:
                fixed = self._complete(got.runner, got.model, talk, "translate.repair")
            except AccountError as exc:
                if not got.rescuer:
                    fatal = exc  # the active model's account: write what was accepted, switch
                elif not got.rescuer_in_route:
                    # The legacy fallback ran dry: stop as before, never switch the route.
                    fatal = FatalProviderError(str(exc), exc.status)
                    fatal.__cause__ = exc  # raised after the lines are written: keep its call
                # A route model rescuing a refused scene: keep what it gave, fail the rest.
                break
            except ABORT_ERRORS as exc:
                self._abort.set()
                fatal = exc  # write what was already accepted (and paid for) first
                break
            except Cancelled as exc:  # Ctrl-C: the same
                fatal = exc
                break
            except LLMError as exc:
                logger.warning("sửa lỗi cảnh %d thất bại: %s", scene.id, exc)
                break
            talk.append(Message(role="assistant", content=fixed))
            problems = self._accept(
                ctx.plan.parse(fixed) if ctx.plan else parse_output(fixed),
                {n: by_ord[n] for n in problems},
                accepted,
                short,
                by_ord,
                lang=ctx.lang,
            )
        # A line still short after repair is probably just terse: better Vietnamese than English
        # (QA still flags the length). Merged lines are not kept: the next one would print twice.
        soft = {n for n in problems if n in short}
        accepted |= {n: short[n] for n in problems if n in soft}
        left = {n: m for n, m in problems.items() if n not in soft}
        return _Lines(accepted, soft, left, talk, fatal)

    @staticmethod
    def _keep_bad(
        runner: LLMRunner, model: str, problems: dict[int, str], reply: str, *, rescuer: bool
    ) -> None:
        runner.keep_bad_reply(
            "translate.fallback" if rescuer else "translate.scene",
            model,
            "; ".join(f"[{n}] {m}" for n, m in sorted(problems.items()))[:1000],
            reply,
        )

    def _remind(
        self,
        runner: LLMRunner,
        model: str,
        messages: list[Message],
        reply: str,
        by_ord: dict[int, repo.SegmentRow],
    ) -> str | None:
        """Ask once more for the lines of a scene whose ``reply`` has none of them; None when
        the model still gives none. More rounds are wasted: there is no draft to repair."""
        if self.repair_rounds < 1:
            return None
        problems = self._accept({}, by_ord, {}, {}, by_ord)
        try:
            again = self._complete(
                runner,
                model,
                [
                    *messages,
                    Message(role="assistant", content=reply),
                    Message(role="user", content=prompt.repair_request(problems)),
                ],
                "translate.repair",
            )
        except ABORT_ERRORS:  # an account error among them: the caller switches the route
            raise
        except LLMError as exc:
            logger.warning("nhắc lại định dạng cho %s thất bại: %s", model, exc)
            return None
        checked = normalize_ids(again) if self.core_v2 else again
        return None if by_ord.keys().isdisjoint(parse_output(checked)) else again

    def _ask_notes(
        self,
        conn: sqlite3.Connection,
        scene: repo.SceneRow,
        runner: LLMRunner,
        model: str,
        messages: list[Message],
        by_ord: dict[int, repo.SegmentRow],
        accepted: dict[int, ParsedLine],
    ) -> LLMError | Cancelled | None:
        """Ask once who speaks to whom, when the model forgot its notes for most of a scene.

        Without them no address check can look at the scene: five such scenes held three quarters
        of all the unchecked speech of a real library. The codes alone cost a few hundred output
        tokens, and the translation is not written again. Returns what has to stop the run once
        the lines are written: they are good without their notes."""
        ordinals = {by_ord[n].id: n for n in accepted}
        speech = [
            (ordinals[u.segment_id], u.idx)
            for u in repo.list_utterances(conn, list(ordinals))
            if u.kind == "speech"
        ]
        noted = {(note.segment, note.utterance) for x in accepted.values() for note in x.notes}
        missing = [key for key in speech if key not in noted]
        if len(missing) < NOTES_MIN_MISSING or 2 * len(missing) < len(speech):
            return None
        ask = Message(
            role="user", content=prompt.notes_request([f"{n}#{idx}" for n, idx in missing])
        )
        try:
            reply = self._complete(runner, model, [*messages, ask], "translate.notes")
        except Cancelled as exc:
            return exc
        except LLMError as exc:
            # Said only once: an agent that left its folder. An account out of quota says so
            # again to the next scene, which then switches the route.
            if isinstance(exc, ABORT_ERRORS) and not isinstance(exc, AccountError):
                self._abort.set()
                return exc
            logger.warning("cảnh %d: chưa có ghi chú người nói: %s", scene.id, exc)
            return None
        wanted = set(missing)
        for note in parse_notes(reply):
            if (note.segment, note.utterance) in wanted:
                wanted.discard((note.segment, note.utterance))
                accepted[note.segment].notes.append(note)
        for line in accepted.values():
            line.notes.sort(key=lambda note: note.utterance)
        return None

    def _check_silent(
        self, scene_id: int, quote: str, runner: LLMRunner, index: int, route: list[RouteEntry]
    ) -> None:
        """Count a scene the active model answered without one requested line. After
        ``SILENT_SCENES`` in a row, a model that cannot translate a neutral line either is dead
        (say, a used-up plan): an account error, so the job moves to the route's next model or
        stops. One that can is only declining these scenes, and the run goes on."""
        model = route[index].model
        with self._lock:
            active = self._is_active(index, route)
            if active:
                self._silent_scenes.add(scene_id)
                if len(self._silent_scenes) < SILENT_SCENES:
                    return
        # A scene still pinned to a model the job left goes straight to the model now in use.
        if active and self._translates_probe(runner, model):
            with self._lock:
                self._silent_scenes.clear()
            return
        raise coded(
            AccountError(
                f"{model} trả lời {SILENT_SCENES} cảnh liền nhau mà không dịch câu nào; "
                f"model nói: “{quote}”"
            ),
            "llm_no_translation",
            model=model,
            scenes=SILENT_SCENES,
            reply=quote,
        )

    def _translates_probe(self, runner: LLMRunner, model: str) -> bool:
        try:
            text = self._complete(runner, model, list(probe_request(model).messages), "probe")
        except NoModelCallError:
            return False
        except TruncatedError, RefusalError, TransientError, RateLimitError:
            return True  # it is there, or it is an outage, which has its own handling
        except ABORT_ERRORS:
            raise
        except ProviderError:
            return False  # must not reach the chapter: it would drop the scenes after this one
        return 1 in parse_output(text)

    def _note_room(
        self, conn: sqlite3.Connection, ctx: Ctx, chapter_id: int, rewritten: set[int]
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
        ctx: Ctx,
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

    def _note_outage(self, scene: repo.SceneRow, outage: bool) -> None:
        if outage:
            with self._lock:
                self._outage_chapters.add(scene.chapter_id)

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
