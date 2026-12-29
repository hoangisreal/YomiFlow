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
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Character
from yomiflow.engines.lines import check_line, parse_notes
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
def resolve_open_issues(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    volume_id: int,
    *,
    max_rounds: int = 2,
    thinking: Thinking = "off",
    max_output_tokens: int = 8_000,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[ResolvedAction], int, int]:
    """Bounded Lock-on-Clean loop resolving open segment-level QA issues.

    Returns ``(actions, rejected_count, rounds_run)``.
    """
    actions: list[ResolvedAction] = []
    rejected = 0
    frozen: set[int] = set()  # TEaR Lock-on-Clean: never retry rejected/escalated lines
    rounds_run = 0

    for round_no in range(1, max(1, max_rounds) + 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled
        with open_db(db_path) as conn:
            vol = repo.get_volume(conn, volume_id)
            lang = "ja" if vol.source_lang == "ja" else "en"
            bible = load_bible(conn, vol.series_id)
            chapters = {c.id: c for c in repo.list_chapters(conn, volume_id)}
            open_list = repo.list_qa_issues(conn, volume_id=volume_id)
            by_seg: dict[int, list[repo.QaIssueRow]] = {}
            for iss in open_list:
                if (
                    iss.segment_id is None
                    or iss.segment_id in frozen
                    or iss.code in SKIP_RESOLVE_CODES
                ):
                    continue
                by_seg.setdefault(iss.segment_id, []).append(iss)
            if not by_seg:
                break
            all_segs = repo.list_segments(conn, volume_id=volume_id)
            trs = repo.get_translations(conn, [s.id for s in all_segs])
            may_edit = repo.editable(trs)
            # Group target segments by scene so each batch shares coherent dialogue context.
            by_scene: dict[int, list[repo.SegmentRow]] = {}
            scene_segs: dict[int, list[repo.SegmentRow]] = {}
            for s in all_segs:
                scene_segs.setdefault(s.scene_id, []).append(s)
                if s.id in by_seg and s.id in may_edit:
                    by_scene.setdefault(s.scene_id, []).append(s)
            if not by_scene:
                break
            active_rules = rules.compile_rules(repo.list_rules(conn, series_id=vol.series_id))
            allowed = leftovers.allowed_words(bible)
            chapter_ords = {c.id: c.ordinal for c in chapters.values()}
            scenes_meta = {sc.id: sc for ch_id in chapters for sc in repo.list_scenes(conn, ch_id)}

        rounds_run = round_no
        sys_prompt = prompt.resolve_system_prompt(bible, lang)
        batches: list[tuple[int, list[repo.SegmentRow]]] = []
        for scene_id, targets in by_scene.items():
            for i in range(0, len(targets), BATCH_TARGET_LIMIT):
                batches.append((scene_id, targets[i : i + BATCH_TARGET_LIMIT]))

        round_changed = False
        for idx, (scene_id, batch) in enumerate(batches, start=1):
            if cancel is not None and cancel.is_set():
                raise Cancelled
            if progress is not None:
                frac = ((round_no - 1) + (idx - 1) / max(1, len(batches))) / max(1, max_rounds)
                progress(
                    min(0.99, frac),
                    f"lượt {round_no}/{max_rounds}: cảnh {idx}/{len(batches)}",
                )
            sc_all = scene_segs[scene_id]
            target_ids = {s.id for s in batch}
            # Collect target segments plus ±CONTEXT_RADIUS surrounding lines.
            keep_indices: set[int] = set()
            for pos, seg in enumerate(sc_all):
                if seg.id in target_ids:
                    for offset in range(-CONTEXT_RADIUS, CONTEXT_RADIUS + 1):
                        if 0 <= pos + offset < len(sc_all):
                            keep_indices.add(pos + offset)
            shown = [sc_all[pos] for pos in sorted(keep_indices)]
            ch = chapters[batch[0].chapter_id]
            sc_row = scenes_meta[scene_id]
            narr_id = bible.narrator_at(vol.ordinal, ch.ordinal)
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
            at = (vol.ordinal, ch.ordinal, shown[0].ordinal)
            until = (vol.ordinal, ch.ordinal, shown[-1].ordinal)
            edges = bible.edges_for(present, at, until)

            context_items = [
                (
                    s.ordinal,
                    s.source_text,
                    trs[s.id].base_text if s.id in trs else "",
                    trs[s.id].notes if s.id in trs else "",
                    [f"[{i.code}] {i.message}" for i in by_seg[s.id]] if s.id in target_ids else [],
                )
                for s in shown
                if s.id in trs
            ]
            if not any(item[4] for item in context_items):
                continue
            user_msg = prompt.resolve_batch_request(
                title=ch.title,
                scene_no=sc_row.ordinal,
                bible=bible,
                edges=edges,
                narrator=narr_char,
                context_items=context_items,
                lang=lang,
            )
            try:
                with call_place(ch.id, scene_id):
                    reply = ask_json(
                        runner,
                        model=model,
                        system=sys_prompt,
                        user=user_msg,
                        schema=ResolveBatchReply,
                        purpose="review.resolve",
                        thinking=thinking,
                        max_output_tokens=max_output_tokens,
                    )
            except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
                raise
            except LLMError as exc:
                logger.warning("tự xử lý lỗi QA ở cảnh %d thất bại: %s", scene_id, exc)
                frozen.update(target_ids)
                continue

            by_ord = {s.ordinal: s for s in batch}
            seen_ords: set[int] = set()
            with open_db(db_path) as conn:
                utts: dict[int, list[repo.UtteranceRow]] = {}
                for u in repo.list_utterances(conn, [s.id for s in batch]):
                    utts.setdefault(u.segment_id, []).append(u)

                for dec in reply.decisions:
                    target_seg = by_ord.get(dec.ordinal)
                    if target_seg is None or dec.ordinal in seen_ords:
                        continue
                    seg = target_seg
                    seen_ords.add(dec.ordinal)
                    # Re-read the live row so concurrent hand-locks or translator note edits made
                    # while the LLM was running are never overwritten or dismissed.
                    old_tr = repo.get_translations(conn, [seg.id]).get(seg.id)
                    if old_tr is None or old_tr.human_locked:
                        frozen.add(seg.id)
                        continue
                    issues = by_seg.get(seg.id, [])
                    codes = sorted({i.code for i in issues})
                    reason = (dec.reason or "").strip()[:300]

                    if dec.action == "escalate":
                        frozen.add(seg.id)
                        with transaction(conn):
                            repo.add_event(
                                conn,
                                volume_id=volume_id,
                                kind=ESCALATED_EVENT,
                                payload={
                                    "segment_id": seg.id,
                                    "reason": reason,
                                    "codes": codes,
                                    "round": round_no,
                                },
                            )
                        actions.append(
                            ResolvedAction(
                                segment_id=seg.id,
                                chapter_id=seg.chapter_id,
                                ordinal=seg.ordinal,
                                action="escalate",
                                reason=reason,
                                round=round_no,
                                codes=codes,
                                before=old_tr.text,
                            )
                        )
                        continue

                    if dec.action == "dismiss":
                        with transaction(conn):
                            fresh_tr = repo.get_translations(conn, [seg.id]).get(seg.id)
                            if fresh_tr is None or fresh_tr.human_locked:
                                frozen.add(seg.id)
                                continue
                            for iss in issues:
                                repo.resolve_qa_issue(conn, iss.id)
                            repo.add_event(
                                conn,
                                volume_id=volume_id,
                                kind=AUTO_DISMISS_EVENT,
                                payload={
                                    "segment_id": seg.id,
                                    "issue_ids": [i.id for i in issues],
                                    "codes": codes,
                                    "reason": reason,
                                    "round": round_no,
                                },
                            )
                        frozen.add(seg.id)
                        round_changed = True
                        actions.append(
                            ResolvedAction(
                                segment_id=seg.id,
                                chapter_id=seg.chapter_id,
                                ordinal=seg.ordinal,
                                action="dismiss",
                                reason=reason,
                                round=round_no,
                                codes=codes,
                                before=fresh_tr.text,
                            )
                        )
                        continue

                    # dec.action == "fix"
                    # Notes stay as stored: a fix changes the words, not who speaks to whom.
                    cand_raw = parse_reply_text(seg.ordinal, dec.text or "", seg.source_text)
                    if not cand_raw:
                        frozen.add(seg.id)
                        rejected += 1
                        continue
                    old_base = old_tr.base_text
                    problem = check_line(seg.source_text, cand_raw)
                    if problem is None:
                        problem = refine_problem(
                            old_base, cand_raw, source_text=seg.source_text, lang=lang
                        )
                    if problem is None:
                        lp = length_problem(seg.source_text, cand_raw, lang=lang)
                        if lp == SHORT and _plain_len(cand_raw) >= _plain_len(old_base):
                            lp = None
                        problem = lp
                    new_text = repo.nfc(polish(seg.source_text, cand_raw))
                    if problem is None:
                        ruled, _used = rules.apply_rules(seg.source_text, new_text, active_rules)
                        worse = line_checks.regressions(
                            seg,
                            old_tr,
                            ruled,
                            old_tr.notes,
                            utts.get(seg.id, []),
                            bible,
                            vol.ordinal,
                            chapter_ords,
                            allowed,
                            lang=lang,
                        )
                        if worse:
                            problem = "QA kém hơn bản trước: " + "; ".join(worse)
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
                        frozen.add(seg.id)
                        rejected += 1
                        continue
                    if new_text == old_base:
                        frozen.add(seg.id)
                        continue
                    ruled, _used = rules.apply_rules(seg.source_text, new_text, active_rules)
                    try:
                        with transaction(conn):
                            wrote = repo.write_machine_translation(
                                conn,
                                segment_id=seg.id,
                                text=ruled,
                                origin="llm",
                                model=model,
                                cache_key=None,
                                notes=old_tr.notes,
                                flag=repo.RESTART_FLAG
                                if old_tr.flag == repo.RESTART_FLAG
                                else None,
                                raw_text=new_text,
                            )
                            if wrote:
                                repo.add_event(
                                    conn,
                                    volume_id=volume_id,
                                    kind=AUTO_FIX_EVENT,
                                    payload={
                                        "segment_id": seg.id,
                                        "before": old_tr.text,
                                        "after": ruled,
                                        "reason": reason,
                                        "codes": codes,
                                        "round": round_no,
                                    },
                                )
                    except HumanLockedError:
                        frozen.add(seg.id)
                        continue
                    if wrote:
                        round_changed = True
                        actions.append(
                            ResolvedAction(
                                segment_id=seg.id,
                                chapter_id=seg.chapter_id,
                                ordinal=seg.ordinal,
                                action="fix",
                                reason=reason,
                                round=round_no,
                                codes=codes,
                                before=old_tr.text,
                                after=ruled,
                            )
                        )
            # Freeze segments the model skipped so we never loop endlessly on them.
            for seg in batch:
                if seg.ordinal not in seen_ords:
                    frozen.add(seg.id)

        with open_db(db_path) as conn:
            qa_checks.run_qa(conn, volume_id)
        if not round_changed:
            break

    return actions, rejected, rounds_run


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
