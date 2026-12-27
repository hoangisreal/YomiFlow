"""Autonomous AI review, bounded issue auto-resolution, and MAS-LitEval audit (ADR-0023).

Research foundation:
- Targeted segment-level repair beats blanket document rewrites (ACL 2026).
- Verification / regression guards filter false-positive evaluator edits (MQM-APE, COLING 2025).
- Lock-on-Clean freezes rejected or escalated segments across rounds to prevent over-editing
  (TEaR, NAACL 2025 Findings).
- Quality audit combines Terminology (0.3), Narrative/Address Consistency (0.3), and Style (0.4)
  into an Overall Translation Quality Score (MAS-LitEval).

All writes still obey ``human_locked`` via ``repo.write_machine_translation``, run under
``volume_lock`` and ``volume_budget``, and record audit events in the existing ``event`` table
(no schema migration required).
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Character
from yomiflow.engines.lines import check_line, parse_notes
from yomiflow.engines.qa import checks as qa_checks
from yomiflow.engines.qa import leftovers, line_checks
from yomiflow.engines.translate import prompt, rules
from yomiflow.engines.translate.choices import (
    UndoableBatch,
    undoable_batch,
    without_dismissed,
)
from yomiflow.engines.translate.parse import (
    SHORT,
    _plain_len,
    length_problem,
    parse_reply_text,
    polish,
    refine_problem,
)
from yomiflow.engines.translate.reading import ReadResult, still_open
from yomiflow.engines.translate.state import Cancelled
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

logger = logging.getLogger(__name__)

Progress = Callable[[float, str], None]

AUTO_FIX_EVENT = "review.auto_fix"
AUTO_DISMISS_EVENT = "review.auto_dismiss"
ESCALATED_EVENT = "review.escalated"
AUDIT_EVENT = "review.audit"

VOLUME_DRIFT_CODES = frozenset({"glossary_drift", "pronoun_flip", "bible_suspect"})
SKIP_RESOLVE_CODES = frozenset({"untranslated", "override"}) | VOLUME_DRIFT_CODES

ResolveAction = Literal["fix", "dismiss", "escalate"]
Verdict = Literal["ready", "minor_review", "needs_attention"]

# Research weights (MAS-LitEval): Style carries the highest weight in literary prose.
W_TERMINOLOGY = 0.3
W_CONSISTENCY = 0.3
W_STYLE = 0.4
# Share of the sampled chapters the model must have scored before a verdict may say this much.
READY_SCORED_SHARE = 0.8
MINOR_REVIEW_SCORED_SHARE = 0.5
MINOR_REVIEW_MAJORS = 0.01  # major findings per line read

BATCH_TARGET_LIMIT = 12
CONTEXT_RADIUS = 2
MAX_CHAPTER_SAMPLES = 12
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


class ChapterAuditReply(BaseModel):
    terminology_score: int = Field(ge=0, le=100)
    consistency_score: int = Field(ge=0, le=100)
    style_score: int = Field(ge=0, le=100)
    note: str = ""
    highlights: list[str] = Field(default_factory=list)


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


class ChapterAuditScore(BaseModel):
    """One chapter's scores; None when the model's call for it failed (never made up)."""

    chapter_id: int
    ordinal: int
    title: str
    terminology_score: int | None = Field(ge=0, le=100)
    consistency_score: int | None = Field(ge=0, le=100)
    style_score: int | None = Field(ge=0, le=100)
    overall_score: int | None = Field(ge=0, le=100)
    open_issues: int = 0
    note: str = ""
    highlights: list[str] = Field(default_factory=list)


class AuditReport(BaseModel):
    volume_id: int
    model: str
    ran_at: str
    overall_score: int | None = Field(ge=0, le=100)
    terminology_score: int | None = Field(ge=0, le=100)
    consistency_score: int | None = Field(ge=0, le=100)
    style_score: int | None = Field(ge=0, le=100)
    verdict: Verdict
    rounds_run: int = 0
    editor_edits: int = 0
    auto_fixed: int = 0
    auto_dismissed: int = 0
    escalated: int = 0
    rejected: int = 0
    open_issues: int = 0
    open_errors: int = 0
    consistency_findings: list[ConsistencyFinding] = Field(default_factory=list)
    chapters: list[ChapterAuditScore] = Field(default_factory=list)
    chapters_unscored: int = 0  # left out of the averages; absent from older stored reports
    # Marked by the automatic mode (ADR-0025): its audit is the record that the review cycle ran.
    auto_cycle: bool = False
    redo_rounds: int = 0
    redo_written: int = 0
    # Set when every line was read: the counts of its findings stand in place of the scores.
    read: ReadResult | None = None

    @property
    def unseen(self) -> int:
        """What the reading left for the reader, beside the open QA findings."""
        return self.read.to_see if self.read is not None else 0


class ReviewActionLog(BaseModel):
    kind: Literal["fix", "dismiss", "escalate"]
    segment_id: int
    reason: str
    codes: list[str] = Field(default_factory=list)
    before: str = ""
    after: str = ""
    round: int = 1


class ReviewReportView(BaseModel):
    report: AuditReport | None = None
    actions: list[ReviewActionLog] = Field(default_factory=list)
    undoable: UndoableBatch | None = None


def _weighted_otqs(terminology: float, consistency: float, style: float) -> int:
    return round(W_TERMINOLOGY * terminology + W_CONSISTENCY * consistency + W_STYLE * style)


def _average(scores: list[int | None]) -> int:
    """Mean of the chapters that have a score (100 for a volume without chapters)."""
    known = [s for s in scores if s is not None]
    return round(sum(known) / len(known)) if known else 100


def _verdict_for(overall: int | None, open_errors: int, scored_share: float = 1.0) -> Verdict:
    """A few good chapters say little about a volume whose other chapters were not scored."""
    if overall is None or scored_share < MINOR_REVIEW_SCORED_SHARE:
        return "needs_attention"
    if overall >= 82 and open_errors == 0 and scored_share >= READY_SCORED_SHARE:
        return "ready"
    if overall >= 65 and open_errors <= 5:
        return "minor_review"
    return "needs_attention"


def _read_verdict(read: ReadResult, open_errors: int) -> Verdict:
    majors = read.count("major")
    if not read.findings and open_errors == 0 and read.complete:
        return "ready"
    enough = read.lines_read >= READY_SCORED_SHARE * read.lines_total
    if enough and majors <= MINOR_REVIEW_MAJORS * read.lines_read and open_errors <= 5:
        return "minor_review"
    return "needs_attention"


def _deterministic_chapter_scores(
    open_issues: int, open_errors: int, seg_count: int
) -> tuple[int, int, int]:
    """Score for a chapter with no samples, or when audit scoring was switched off."""
    density = open_issues / max(1, seg_count)
    penalty = min(45, round(density * 120) + open_errors * 8)
    base = max(40, 92 - penalty)
    return base, base, base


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


# ---------------------------------------------------------------- MAS-LitEval Audit
def _pick_samples(
    segs: list[repo.SegmentRow],
    trs: dict[int, repo.TranslationRow],
    limit: int = MAX_CHAPTER_SAMPLES,
) -> list[tuple[int, str, str]]:
    done = [(s.ordinal, s.source_text, trs[s.id].text) for s in segs if s.id in trs]
    if len(done) <= limit:
        return done
    step = (len(done) - 1) / (limit - 1)
    picks = sorted({round(i * step) for i in range(limit)})
    return [done[i] for i in picks]


def audit_volume_quality(
    db_path: Path,
    runner: LLMRunner,
    model: str,
    volume_id: int,
    *,
    thinking: Thinking = "off",
    max_output_tokens: int = 4_000,
    rounds_run: int = 0,
    editor_edits: int = 0,
    actions: list[ResolvedAction] | None = None,
    rejected: int = 0,
    consistency_findings: list[ConsistencyFinding] | None = None,
    score_with_llm: bool = True,
    auto_cycle: bool = False,
    redo_rounds: int = 0,
    redo_written: int = 0,
    read: ReadResult | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> AuditReport:
    """Compute MAS-LitEval chapter & volume scores and persist them in ``review.audit`` event.

    With ``read`` (every line was read) no chapter is scored: a sample would say less."""
    actions = actions or []
    consistency_findings = consistency_findings or []
    with open_db(db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        lang = "ja" if vol.source_lang == "ja" else "en"
        bible = load_bible(conn, vol.series_id)
        chapters = repo.list_chapters(conn, volume_id)
        all_issues = repo.list_qa_issues(conn, volume_id=volume_id)
        all_segs = repo.list_segments(conn, volume_id=volume_id)
        trs = repo.get_translations(conn, [s.id for s in all_segs])

    segs_by_ch: dict[int, list[repo.SegmentRow]] = {}
    for s in all_segs:
        segs_by_ch.setdefault(s.chapter_id, []).append(s)
    issues_by_ch: dict[int, list[repo.QaIssueRow]] = {}
    seg_to_ch = {s.id: s.chapter_id for s in all_segs}
    for iss in all_issues:
        if iss.segment_id is not None and iss.segment_id in seg_to_ch:
            issues_by_ch.setdefault(seg_to_ch[iss.segment_id], []).append(iss)

    sys_prompt = prompt.audit_system_prompt(bible, lang)
    ch_scores: list[ChapterAuditScore] = []
    sampled = unscored = 0  # chapters the model was asked about, and those it did not score
    for idx, ch in enumerate(chapters if read is None else [], start=1):
        if cancel is not None and cancel.is_set():
            raise Cancelled
        if progress is not None:
            progress((idx - 1) / max(1, len(chapters)), f"chấm chương {idx}/{len(chapters)}")
        ch_segs = segs_by_ch.get(ch.id, [])
        ch_issues = issues_by_ch.get(ch.id, [])
        ch_errors = sum(1 for i in ch_issues if i.severity == "error")
        samples = _pick_samples(ch_segs, trs)
        scores: tuple[int, int, int] | None = _deterministic_chapter_scores(
            len(ch_issues), ch_errors, len(ch_segs)
        )
        note = ""
        highlights: list[str] = []
        if score_with_llm and samples:
            sampled += 1
            sample_ords = {ord_ for ord_, _, _ in samples}
            sample_segs = [s for s in ch_segs if s.ordinal in sample_ords] or ch_segs
            present = bible.present_characters(" ".join(s.plain_text for s in sample_segs))
            narr_id = bible.narrator_at(vol.ordinal, ch.ordinal)
            if narr_id:
                present.add(narr_id)
            at = (vol.ordinal, ch.ordinal, sample_segs[0].ordinal)
            until = (vol.ordinal, ch.ordinal, sample_segs[-1].ordinal)
            edges = bible.edges_for(present, at, until)
            try:
                with call_place(ch.id):
                    res = ask_json(
                        runner,
                        model=model,
                        system=sys_prompt,
                        user=prompt.audit_chapter_request(
                            chapter_title=ch.title,
                            bible=bible,
                            edges=edges,
                            samples=samples,
                            open_issues=len(ch_issues),
                            lang=lang,
                        ),
                        schema=ChapterAuditReply,
                        purpose="review.audit",
                        thinking=thinking,
                        max_output_tokens=max_output_tokens,
                    )
                scores = (res.terminology_score, res.consistency_score, res.style_score)
                note = res.note.strip()
                highlights = [h.strip() for h in res.highlights[:3] if h.strip()]
            except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
                raise
            except LLMError as exc:
                logger.warning("chấm điểm chương %d thất bại: %s", ch.id, exc)
                # A computed score here would stand under the model's name (92 when QA is clean).
                scores = None
                unscored += 1
        term_s, cons_s, style_s = scores or (None, None, None)
        ch_scores.append(
            ChapterAuditScore(
                chapter_id=ch.id,
                ordinal=ch.ordinal,
                title=ch.title,
                terminology_score=term_s,
                consistency_score=cons_s,
                style_score=style_s,
                overall_score=None if scores is None else _weighted_otqs(*scores),
                open_issues=len(ch_issues),
                note=note,
                highlights=highlights,
            )
        )

    term_avg = cons_avg = style_avg = overall = None
    if read is None and (
        not sampled or unscored < sampled
    ):  # else only textless chapters' computed scores are left
        term_avg = _average([c.terminology_score for c in ch_scores])
        cons_avg = _average([c.consistency_score for c in ch_scores])
        style_avg = _average([c.style_score for c in ch_scores])
        overall = _weighted_otqs(term_avg, cons_avg, style_avg)
    open_errors = sum(1 for i in all_issues if i.severity == "error")
    report = AuditReport(
        volume_id=volume_id,
        model=model,
        ran_at=read.started_at if read is not None else datetime.now(UTC).isoformat(),
        overall_score=overall,
        terminology_score=term_avg,
        consistency_score=cons_avg,
        style_score=style_avg,
        verdict=(
            _verdict_for(overall, open_errors, 1 - unscored / max(1, sampled))
            if read is None
            else _read_verdict(read, open_errors)
        ),
        rounds_run=rounds_run,
        editor_edits=editor_edits,
        auto_fixed=sum(1 for a in actions if a.action == "fix"),
        auto_dismissed=sum(1 for a in actions if a.action == "dismiss"),
        escalated=sum(1 for a in actions if a.action == "escalate"),
        rejected=rejected,
        open_issues=len(all_issues),
        open_errors=open_errors,
        consistency_findings=consistency_findings,
        chapters=ch_scores,
        chapters_unscored=unscored,
        auto_cycle=auto_cycle,
        redo_rounds=redo_rounds,
        redo_written=redo_written,
        read=read,
    )
    with open_db(db_path) as conn, transaction(conn):
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind=AUDIT_EVENT,
            payload=report.model_dump(),
        )
    return report


def add_rest_of_reading(db_path: Path, report: AuditReport, read: ReadResult) -> AuditReport:
    """The report of a cycle whose reading was not finished, with what was read since."""
    assert report.read is not None
    stuck = not read.complete and read.lines_read <= report.read.lines_read
    done = report.model_copy(
        update={"read": read.model_copy(update={"stuck": stuck}), "ran_at": read.started_at}
    )
    done.verdict = _read_verdict(read, report.open_errors)
    with open_db(db_path) as conn, transaction(conn):
        repo.add_event(
            conn, volume_id=report.volume_id, kind=AUDIT_EVENT, payload=done.model_dump()
        )
    return done


def load_review_report(conn: sqlite3.Connection, volume_id: int) -> ReviewReportView:
    """Return latest ``AuditReport`` plus recent auto-fix / auto-dismiss / escalated actions."""
    latest = repo.event_since(conn, volume_id=volume_id, kind=AUDIT_EVENT)
    reset = repo.newest_event_id(conn, volume_id, repo.VOLUME_RESET)  # that text is gone
    report = AuditReport.model_validate(latest.payload) if latest else None
    if report is not None and report.read is not None:
        read = without_dismissed(conn, volume_id, report.read, reset)
        trs = repo.get_translations(conn, [f.segment_id for f in read.findings])
        report.read = still_open(read, trs)
        for f in report.read.findings:
            f.current = trs[f.segment_id].text
            f.source = repo.get_segment(conn, f.segment_id).plain_text
        report.verdict = _read_verdict(report.read, report.open_errors)
    actions: list[ReviewActionLog] = []
    for event_kind, action_name in (
        (AUTO_FIX_EVENT, "fix"),
        (AUTO_DISMISS_EVENT, "dismiss"),
        (ESCALATED_EVENT, "escalate"),
    ):
        events = repo.list_events(conn, volume_id=volume_id, kind=event_kind, after_id=reset)
        for payload in events[-50:]:
            actions.append(
                ReviewActionLog(
                    kind=action_name,  # type: ignore[arg-type]
                    segment_id=int(payload.get("segment_id", 0)),
                    reason=str(payload.get("reason", "")),
                    codes=list(payload.get("codes", [])),
                    before=str(payload.get("before", "")),
                    after=str(payload.get("after", "")),
                    round=int(payload.get("round", 1)),
                )
            )
    actions.sort(key=lambda a: (a.round, a.segment_id), reverse=True)
    batch = undoable_batch(conn, volume_id)
    undoable = UndoableBatch(batch_id=batch[0].batch_id, lines=batch[1]) if batch else None
    return ReviewReportView(report=report, actions=actions[:100], undoable=undoable)
