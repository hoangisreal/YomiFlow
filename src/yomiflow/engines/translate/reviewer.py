"""Autonomous AI review: bounded issue auto-resolution and volume consistency (ADR-0023).

Research foundation:
- Targeted segment-level repair beats blanket document rewrites (ACL 2026).
- Verification / regression guards filter false-positive evaluator edits (MQM-APE, COLING 2025).
- Lock-on-Clean freezes rejected or escalated segments across rounds to prevent over-editing
  (TEaR, NAACL 2025 Findings).

All writes still obey ``human_locked`` via ``repo.write_machine_translation``, run under
``volume_lock`` and ``volume_budget``, and record audit events in the existing ``event`` table
(no schema migration required).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Bible, Character
from yomiflow.engines.lines import check_line, parse_notes
from yomiflow.engines.pool import run_pool
from yomiflow.engines.qa import checks as qa_checks
from yomiflow.engines.qa import leftovers, line_checks
from yomiflow.engines.translate import prompt, rules
from yomiflow.engines.translate.parse import (
    SHORT,
    _plain_len,
    length_problem,
    parse_reply_text,
    polish,
    refine_problem,
)
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import LLMRunner, call_place
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import HumanLockedError
from yomiflow.shared.errors import Cancelled
from yomiflow.shared.source_lang import SourceLang

logger = logging.getLogger(__name__)

Progress = Callable[[float, str], None]

AUTO_FIX_EVENT = "review.auto_fix"
AUTO_DISMISS_EVENT = "review.auto_dismiss"
ESCALATED_EVENT = "review.escalated"

VOLUME_DRIFT_CODES = frozenset({"glossary_drift", "pronoun_flip", "bible_suspect"})
SKIP_RESOLVE_CODES = frozenset({"untranslated", "override"}) | VOLUME_DRIFT_CODES

ResolveAction = Literal["fix", "dismiss", "escalate"]

BATCH_TARGET_LIMIT = 12
CONTEXT_RADIUS = 2
REVIEW_TEMPERATURE = 0.2


# ---------------------------------------------------------------- JSON reply schemas
class ResolveDecision(BaseModel):
    ordinal: int
    action: ResolveAction
    text: str | None = None
    reason: str = ""


class ResolveBatchReply(BaseModel):
    decisions: list[ResolveDecision] = Field(default_factory=list)


class ConsistencyFinding(BaseModel):
    code: str
    summary: str
    recommendation: str
    severity: Literal["info", "warn", "error"] = "warn"


class ConsistencyReply(BaseModel):
    findings: list[ConsistencyFinding] = Field(default_factory=list)


# ---------------------------------------------------------------- stored report views
class ResolvedAction(BaseModel):
    segment_id: int
    chapter_id: int
    ordinal: int
    action: ResolveAction
    reason: str
    round: int
    codes: list[str] = Field(default_factory=list)
    before: str = ""
    after: str = ""


# ---------------------------------------------------------------- Auto-Resolve loop
class ResolveState(BaseModel):
    """Where a bounded loop is: what a stopped one needs to go on without asking again."""

    round: int = 1
    asked: list[int] = Field(default_factory=list)  # lines of this round that had their turn
    frozen: list[int] = Field(default_factory=list)  # Lock-on-Clean: not asked in a later round
    changed: bool = False  # this round changed a line, so another one may find something
    unanswered: bool = False  # the model gave no usable answer about some lines
    rounds_run: int = 0
    rejected: int = 0
    actions: list[ResolvedAction] = Field(default_factory=list)


@dataclass(frozen=True)
class _Round:
    """The volume as one round finds it."""

    vol: repo.VolumeRow
    lang: SourceLang
    bible: Bible
    chapters: dict[int, repo.ChapterRow]
    scenes: dict[int, repo.SceneRow]
    scene_segs: dict[int, list[repo.SegmentRow]]
    trs: dict[int, repo.TranslationRow]
    issues: dict[int, list[repo.QaIssueRow]]  # open findings by line
    batches: list[tuple[int, list[repo.SegmentRow]]]  # (scene, lines to ask about)
    rules: list[rules.CompiledRule]
    allowed: set[str]

    def codes(self, seg: repo.SegmentRow) -> list[str]:
        return sorted({i.code for i in self.issues.get(seg.id, [])})


def _open_round(conn: sqlite3.Connection, volume_id: int, skip: set[int]) -> _Round:
    vol = repo.get_volume(conn, volume_id)
    bible = load_bible(conn, vol.series_id)
    chapters = {c.id: c for c in repo.list_chapters(conn, volume_id)}
    issues: dict[int, list[repo.QaIssueRow]] = {}
    for iss in repo.list_qa_issues(conn, volume_id=volume_id):
        if (
            iss.segment_id is not None
            and iss.segment_id not in skip
            and iss.code not in SKIP_RESOLVE_CODES
        ):
            issues.setdefault(iss.segment_id, []).append(iss)
    all_segs = repo.list_segments(conn, volume_id=volume_id)
    trs = repo.get_translations(conn, [s.id for s in all_segs])
    may_edit = repo.editable(trs)
    # Group target segments by scene so each batch shares coherent dialogue context.
    by_scene: dict[int, list[repo.SegmentRow]] = {}
    scene_segs: dict[int, list[repo.SegmentRow]] = {}
    for s in all_segs:
        scene_segs.setdefault(s.scene_id, []).append(s)
        if s.id in issues and s.id in may_edit:
            by_scene.setdefault(s.scene_id, []).append(s)
    return _Round(
        vol=vol,
        lang="ja" if vol.source_lang == "ja" else "en",
        bible=bible,
        chapters=chapters,
        scenes={sc.id: sc for ch_id in chapters for sc in repo.list_scenes(conn, ch_id)},
        scene_segs=scene_segs,
        trs=trs,
        issues=issues,
        batches=[
            (scene_id, targets[i : i + BATCH_TARGET_LIMIT])
            for scene_id, targets in by_scene.items()
            for i in range(0, len(targets), BATCH_TARGET_LIMIT)
        ],
        rules=rules.compile_rules(repo.list_rules(conn, series_id=vol.series_id)),
        allowed=leftovers.allowed_words(bible),
    )


def _batch_request(view: _Round, scene_id: int, batch: list[repo.SegmentRow]) -> str:
    """The lines to decide on, with ±CONTEXT_RADIUS lines around each and who is there."""
    scene = view.scene_segs[scene_id]
    bible, trs = view.bible, view.trs
    target_ids = {s.id for s in batch}
    near = {
        pos + offset
        for pos, seg in enumerate(scene)
        if seg.id in target_ids
        for offset in range(-CONTEXT_RADIUS, CONTEXT_RADIUS + 1)
        if 0 <= pos + offset < len(scene)
    }
    shown = [scene[pos] for pos in sorted(near)]
    ch = view.chapters[batch[0].chapter_id]
    narr_id = bible.narrator_at(view.vol.ordinal, ch.ordinal)
    narr_char = bible.by_id(narr_id) if narr_id else None
    present = bible.present_characters(" ".join(s.plain_text for s in shown))
    if isinstance(narr_char, Character):
        present.add(narr_char.id)
    for s in shown:
        if s.id in trs:
            for note in parse_notes(trs[s.id].notes or ""):
                for code in (note.speaker, note.addressee):
                    if (who := bible.character(code)) is not None:
                        present.add(who.id)
    return prompt.resolve_batch_request(
        title=ch.title,
        scene_no=view.scenes[scene_id].ordinal,
        bible=bible,
        edges=bible.edges_for(
            present,
            (view.vol.ordinal, ch.ordinal, shown[0].ordinal),
            (view.vol.ordinal, ch.ordinal, shown[-1].ordinal),
        ),
        narrator=narr_char,
        context_items=[
            (
                s.ordinal,
                s.source_text,
                trs[s.id].base_text,
                trs[s.id].notes,
                [f"[{i.code}] {i.message}" for i in view.issues[s.id]]
                if s.id in target_ids
                else [],
            )
            for s in shown
            if s.id in trs
        ],
        lang=view.lang,
    )


def _escalate(
    conn: sqlite3.Connection, view: _Round, seg: repo.SegmentRow, done: ResolvedAction
) -> ResolvedAction:
    with transaction(conn):
        repo.add_event(
            conn,
            volume_id=view.vol.id,
            kind=ESCALATED_EVENT,
            payload={
                "segment_id": seg.id,
                "reason": done.reason,
                "codes": done.codes,
                "round": done.round,
            },
        )
    return done


def _dismiss(
    conn: sqlite3.Connection, view: _Round, seg: repo.SegmentRow, done: ResolvedAction
) -> ResolvedAction | None:
    issues = view.issues[seg.id]
    with transaction(conn):
        fresh = repo.get_translations(conn, [seg.id]).get(seg.id)
        if fresh is None or fresh.human_locked:
            return None
        for iss in issues:
            repo.resolve_qa_issue(conn, iss.id)
        repo.add_event(
            conn,
            volume_id=view.vol.id,
            kind=AUTO_DISMISS_EVENT,
            payload={
                "segment_id": seg.id,
                "issue_ids": [i.id for i in issues],
                "codes": done.codes,
                "reason": done.reason,
                "round": done.round,
            },
        )
    return done.model_copy(update={"before": fresh.text})


def _fix_problem(
    view: _Round,
    seg: repo.SegmentRow,
    old: repo.TranslationRow,
    text: str,
    ruled: str,
    utterances: list[repo.UtteranceRow],
) -> str | None:
    """Why this correction may not replace the line, or None."""
    problem = check_line(seg.source_text, text) or refine_problem(
        old.base_text, text, source_text=seg.source_text, lang=view.lang
    )
    if problem is not None:
        return problem
    problem = length_problem(seg.source_text, text, lang=view.lang)
    if problem is not None and not (
        problem == SHORT and _plain_len(text) >= _plain_len(old.base_text)
    ):
        return problem
    worse = line_checks.regressions(
        seg,
        old,
        ruled,
        old.notes,
        utterances,
        view.bible,
        view.vol.ordinal,
        {c.id: c.ordinal for c in view.chapters.values()},
        view.allowed,
        lang=view.lang,
    )
    return "QA kém hơn bản trước: " + "; ".join(worse) if worse else None


def _fix(
    conn: sqlite3.Connection,
    view: _Round,
    seg: repo.SegmentRow,
    old: repo.TranslationRow,
    text: str,
    done: ResolvedAction,
    *,
    model: str,
    utterances: list[repo.UtteranceRow],
) -> ResolvedAction | Literal["rejected"] | None:
    # Notes stay as stored: a fix changes the words, not who speaks to whom.
    cand_raw = parse_reply_text(seg.ordinal, text, seg.source_text)
    if not cand_raw:
        return "rejected"
    new_text = repo.nfc(polish(seg.source_text, cand_raw))
    ruled, _used = rules.apply_rules(seg.source_text, new_text, view.rules)
    problem = _fix_problem(view, seg, old, cand_raw, ruled, utterances)
    if problem is not None:
        logger.warning("AI review bị từ chối ở đoạn %d: %s", seg.id, problem)
        with transaction(conn):
            repo.record_attempt(
                conn,
                segment_id=seg.id,
                text=cand_raw[:2000],
                origin="llm",
                model=model,
                cache_key=None,
                valid=False,
                error=redact(f"review: {problem}")[:500],
            )
        return "rejected"
    if new_text == old.base_text:
        return None
    try:
        with transaction(conn):  # the notes are read and written under one lock
            now = repo.get_translations(conn, [seg.id]).get(seg.id)
            if now is None:
                return None
            wrote = repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text=ruled,
                origin="llm",
                model=model,
                cache_key=None,
                notes=now.notes,
                flag=repo.RESTART_FLAG if now.flag == repo.RESTART_FLAG else None,
                raw_text=new_text,
            )
            if not wrote:
                return None
            repo.add_event(
                conn,
                volume_id=view.vol.id,
                kind=AUTO_FIX_EVENT,
                payload={
                    "segment_id": seg.id,
                    "before": old.text,
                    "after": ruled,
                    "reason": done.reason,
                    "codes": done.codes,
                    "round": done.round,
                },
            )
    except HumanLockedError:
        return None
    return done.model_copy(update={"after": ruled})


def _carry_out(
    conn: sqlite3.Connection,
    view: _Round,
    batch: list[repo.SegmentRow],
    decisions: list[ResolveDecision],
    state: ResolveState,
    model: str,
) -> None:
    """Do what the model decided, line by line; a line it left out is not asked again."""
    by_ord = {s.ordinal: s for s in batch}
    frozen = {s.id for s in batch}
    utts: dict[int, list[repo.UtteranceRow]] = {}
    for u in repo.list_utterances(conn, [s.id for s in batch]):
        utts.setdefault(u.segment_id, []).append(u)
    for dec in decisions:
        seg = by_ord.pop(dec.ordinal, None)
        if seg is None:
            continue
        # Re-read the live row so concurrent hand-locks or translator note edits made
        # while the LLM was running are never overwritten or dismissed.
        old = repo.get_translations(conn, [seg.id]).get(seg.id)
        if old is None or old.human_locked:
            continue
        plan = ResolvedAction(
            segment_id=seg.id,
            chapter_id=seg.chapter_id,
            ordinal=seg.ordinal,
            action=dec.action,
            reason=(dec.reason or "").strip()[:300],
            round=state.round,
            codes=view.codes(seg),
            before=old.text,
        )
        done: ResolvedAction | Literal["rejected"] | None
        if dec.action == "escalate":
            done = _escalate(conn, view, seg, plan)
        elif dec.action == "dismiss":
            done = _dismiss(conn, view, seg, plan)
        else:
            done = _fix(
                conn,
                view,
                seg,
                old,
                dec.text or "",
                plan,
                model=model,
                utterances=utts.get(seg.id, []),
            )
        if done == "rejected":
            state.rejected += 1
        elif isinstance(done, ResolvedAction):
            state.actions.append(done)
            state.changed |= dec.action != "escalate"
            if dec.action == "fix":  # the next round looks at the new text
                frozen.discard(seg.id)
    state.frozen.extend(sorted(frozen))


def _resolve_round(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    view: _Round,
    state: ResolveState,
    *,
    max_rounds: int,
    thinking: Thinking,
    max_output_tokens: int,
    concurrency: int,
    progress: Progress | None,
    cancel: threading.Event | None,
    save: Callable[[], None] | None,
) -> None:
    """Ask about every batch of the round. Each request shows the lines as the round found them,
    so the batches do not wait for each other; what they decide is written one at a time."""
    system = prompt.resolve_system_prompt(view.bible, view.lang)
    total, last = len(view.batches), max(1, max_rounds)
    lock = threading.Lock()
    started = 0

    def resolve(item: tuple[int, list[repo.SegmentRow]]) -> None:
        nonlocal started
        scene_id, batch = item
        with lock:
            if cancel is not None and cancel.is_set():  # it may have come during the wait
                return
            started += 1
            if progress is not None:
                progress(
                    min(0.99, (state.round - 1 + (started - 1) / total) / last),
                    f"lượt {state.round}/{max_rounds}: cảnh {started}/{total}",
                )
        decisions: list[ResolveDecision] | None = None
        try:
            with call_place(batch[0].chapter_id, scene_id):
                decisions = ask_json(
                    runner,
                    model=model,
                    system=system,
                    user=_batch_request(view, scene_id, batch),
                    schema=ResolveBatchReply,
                    purpose="review.resolve",
                    thinking=thinking,
                    max_output_tokens=max_output_tokens,
                ).decisions
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise
        except LLMError as exc:
            logger.warning("tự xử lý lỗi QA ở cảnh %d thất bại: %s", scene_id, exc)
        with lock:
            state.unanswered |= decisions is None
            with open_db(db_path) as conn:
                _carry_out(conn, view, batch, decisions or [], state, model)
            state.asked.extend(s.id for s in batch)
            if save is not None:
                save()

    run_pool(resolve, view.batches, workers=concurrency, halt=runner.stop_calls, first_alone=True)
    if cancel is not None and cancel.is_set():
        raise Cancelled
    state.actions.sort(key=lambda a: (a.round, a.chapter_id, a.ordinal))


def resolve_open_issues(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    volume_id: int,
    *,
    max_rounds: int = 2,
    thinking: Thinking = "off",
    max_output_tokens: int = 8_000,
    concurrency: int = 1,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    state: ResolveState | None = None,
    save: Callable[[], None] | None = None,
) -> tuple[list[ResolvedAction], int, int]:
    """Bounded Lock-on-Clean loop resolving open segment-level QA issues.

    Returns ``(actions, rejected_count, rounds_run)``. ``state`` is brought up to date and
    ``save`` called after each batch; a loop given the ``state`` of a stopped one goes on there.
    """
    state = ResolveState() if state is None else state
    last = max(1, max_rounds)
    while state.round <= last:
        if cancel is not None and cancel.is_set():
            raise Cancelled
        with open_db(db_path) as conn:
            view = _open_round(conn, volume_id, {*state.frozen, *state.asked})
        if not view.batches and not state.asked:
            break
        state.rounds_run = state.round
        _resolve_round(
            db_path,
            runner,
            model,
            view,
            state,
            max_rounds=max_rounds,
            thinking=thinking,
            max_output_tokens=max_output_tokens,
            concurrency=concurrency,
            progress=progress,
            cancel=cancel,
            save=save,
        )
        with open_db(db_path) as conn:
            qa_checks.run_qa(conn, volume_id)
        if not state.changed:
            break
        state.round += 1
        state.asked, state.changed = [], False
    return state.actions, state.rejected, state.rounds_run


# ---------------------------------------------------------------- Volume consistency
def review_volume_consistency(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    volume_id: int,
    *,
    thinking: Thinking = "off",
    max_output_tokens: int = 4_000,
) -> list[ConsistencyFinding]:
    """Summarize volume-level drift findings (glossary_drift, pronoun_flip, bible_suspect)."""
    with open_db(db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        lang = "ja" if vol.source_lang == "ja" else "en"
        bible = load_bible(conn, vol.series_id)
        drift = [
            i
            for i in repo.list_qa_issues(conn, volume_id=volume_id)
            if i.code in VOLUME_DRIFT_CODES
        ]
        if not drift:
            return []
        all_segs = {s.id: s for s in repo.list_segments(conn, volume_id=volume_id)}
        trs = repo.get_translations(conn, list(all_segs))
    items: list[tuple[str, str, list[str]]] = []
    for iss in drift[:15]:
        samples: list[str] = []
        if iss.segment_id is not None and iss.segment_id in all_segs:
            seg = all_segs[iss.segment_id]
            vi = trs[seg.id].text if seg.id in trs else ""
            samples.append(f"[{seg.ordinal}] {vi[:180]}")
        items.append((iss.code, iss.message, samples))
    try:
        reply = ask_json(
            runner,
            model=model,
            system=prompt.consistency_system_prompt(bible, lang),
            user=prompt.consistency_request(items),
            schema=ConsistencyReply,
            purpose="review.consistency",
            thinking=thinking,
            max_output_tokens=max_output_tokens,
        )
        return reply.findings
    except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
        raise
    except LLMError as exc:
        logger.warning("rà soát nhất quán toàn tập %d thất bại: %s", volume_id, exc)
        return [
            ConsistencyFinding(
                code=i.code,
                summary=i.message,
                recommendation="Kiểm tra sổ tay và sửa thủ công nếu cần.",
                severity="warn",
            )
            for i in drift[:10]
        ]
