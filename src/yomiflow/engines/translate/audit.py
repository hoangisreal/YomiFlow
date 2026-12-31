"""The quality audit that ends an AI review, and the report the reader sees (ADR-0023).

The audit combines Terminology (0.3), Narrative/Address Consistency (0.3), and Style (0.4) into an
Overall Translation Quality Score (MAS-LitEval); a whole read stands in its place. Reports are
``event`` rows.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.engines.pool import run_pool
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import chapter_keys
from yomiflow.engines.translate.choices import (
    UndoableBatch,
    undoable_batch,
    without_dismissed,
)
from yomiflow.engines.translate.reading import ReadResult, still_open
from yomiflow.engines.translate.reviewer import (
    AUTO_DISMISS_EVENT,
    AUTO_FIX_EVENT,
    ESCALATED_EVENT,
    ConsistencyFinding,
    Progress,
    ResolvedAction,
)
from yomiflow.engines.translate.window import who_is_there
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    LLMError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.runtime import LLMRunner, call_place
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import Cancelled

logger = logging.getLogger(__name__)

AUDIT_EVENT = "review.audit"
SCORE_EVENT = "review.score"  # the answer for one chapter of an audit

Verdict = Literal["ready", "minor_review", "needs_attention"]

# Research weights (MAS-LitEval): Style carries the highest weight in literary prose.
W_TERMINOLOGY = 0.3
W_CONSISTENCY = 0.3
W_STYLE = 0.4
# Share of the sampled chapters the model must have scored before a verdict may say this much.
READY_SCORED_SHARE = 0.8
MINOR_REVIEW_SCORED_SHARE = 0.5
MINOR_REVIEW_MAJORS = 0.01  # major findings per line read

MAX_CHAPTER_SAMPLES = 12


class ChapterAuditReply(BaseModel):
    terminology_score: int = Field(ge=0, le=100)
    consistency_score: int = Field(ge=0, le=100)
    style_score: int = Field(ge=0, le=100)
    note: str = ""
    highlights: list[str] = Field(default_factory=list)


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
    concurrency: int = 1,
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
        trs = repo.current(repo.get_translations(conn, [s.id for s in all_segs]))
        known_as = chapter_keys(conn, volume_id)
        stored = {
            str(e["key"]): e for e in repo.list_events(conn, volume_id=volume_id, kind=SCORE_EVENT)
        }

    segs_by_ch: dict[int, list[repo.SegmentRow]] = {}
    for s in all_segs:
        segs_by_ch.setdefault(s.chapter_id, []).append(s)
    issues_by_ch: dict[int, list[repo.QaIssueRow]] = {}
    seg_to_ch = {s.id: s.chapter_id for s in all_segs}
    for iss in all_issues:
        if iss.segment_id is not None and iss.segment_id in seg_to_ch:
            issues_by_ch.setdefault(seg_to_ch[iss.segment_id], []).append(iss)

    sys_prompt = prompt.audit_system_prompt(bible, lang)
    asked: dict[int, tuple[str, str]] = {}  # chapter → (key, request)
    for ch in chapters if read is None and score_with_llm else []:
        ch_segs = segs_by_ch.get(ch.id, [])
        samples = _pick_samples(ch_segs, trs)
        if not samples:
            continue
        sample_ords = {ord_ for ord_, _, _ in samples}
        sample_segs = [s for s in ch_segs if s.ordinal in sample_ords] or ch_segs
        present = who_is_there(bible, (vol.ordinal, ch.ordinal), sample_segs)
        at = (vol.ordinal, ch.ordinal, sample_segs[0].ordinal)
        until = (vol.ordinal, ch.ordinal, sample_segs[-1].ordinal)
        request = prompt.audit_chapter_request(
            chapter_title=ch.title,
            bible=bible,
            edges=bible.edges_for(present, at, until),
            samples=samples,
            open_issues=len(issues_by_ch.get(ch.id, [])),
            lang=lang,
        )
        # Everything the score depends on: a stopped audit goes on where it was, and a later
        # one pays only for the chapters that changed.
        parts = (
            prompt.version_for(prompt.AUDIT_VERSION, lang),
            f"{runner.provider.name}:{model}:{thinking}",
            str(known_as.get(ch.id, ch.id)),
            sys_prompt,
            request,
        )
        asked[ch.id] = (hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24], request)
    replies = {
        ch_id: ChapterAuditReply.model_validate(stored[key]["reply"])
        for ch_id, (key, _) in asked.items()
        if key in stored
    }
    lock = threading.Lock()
    settled = len(chapters) - len(asked) + len(replies)

    def score(ch_id: int) -> None:
        nonlocal settled
        if cancel is not None and cancel.is_set():
            return
        key, request = asked[ch_id]
        try:
            with call_place(ch_id):
                if runner.provider.name == "echo":
                    # Offline benchmarks count the actual prompt but cannot grade the chapter.
                    runner.complete(
                        LLMRequest(
                            model=model,
                            messages=(
                                Message(role="system", content=sys_prompt),
                                Message(role="user", content=request),
                            ),
                            json_mode=True,
                            thinking=thinking,
                            max_output_tokens=max_output_tokens,
                        ),
                        purpose="review.audit",
                    )
                    return
                reply = ask_json(
                    runner,
                    model=model,
                    system=sys_prompt,
                    user=request,
                    schema=ChapterAuditReply,
                    purpose="review.audit",
                    thinking=thinking,
                    max_output_tokens=max_output_tokens,
                )
        except FatalProviderError, BudgetExceededError, MissingAPIKeyError:
            raise
        except LLMError as exc:
            logger.warning("chấm điểm chương %d thất bại: %s", ch_id, exc)
        else:
            with open_db(db_path) as conn, transaction(conn):
                payload = {"key": key, "reply": reply.model_dump()}
                repo.add_event(conn, volume_id=volume_id, kind=SCORE_EVENT, payload=payload)
            replies[ch_id] = reply
        with lock:
            settled += 1
            if progress is not None:
                progress(settled / len(chapters), f"chấm chương {settled}/{len(chapters)}")

    todo = [ch_id for ch_id in asked if ch_id not in replies]
    run_pool(score, todo, workers=concurrency, halt=runner.stop_calls, first_alone=True)
    if cancel is not None and cancel.is_set():
        raise Cancelled

    ch_scores: list[ChapterAuditScore] = []
    # Chapters the model was asked about, and those it did not score.
    sampled, unscored = len(asked), len(asked) - len(replies)
    for ch in chapters if read is None else []:
        ch_issues = issues_by_ch.get(ch.id, [])
        scores: tuple[int, int, int] | None
        res = replies.get(ch.id)
        if res is not None:
            scores = (res.terminology_score, res.consistency_score, res.style_score)
        elif ch.id in asked:
            # A computed score here would stand under the model's name (92 when QA is clean).
            scores = None
        else:
            ch_errors = sum(1 for i in ch_issues if i.severity == "error")
            scores = _deterministic_chapter_scores(
                len(ch_issues), ch_errors, len(segs_by_ch.get(ch.id, []))
            )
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
                note=res.note.strip() if res is not None else "",
                highlights=[h.strip() for h in res.highlights[:3] if h.strip()] if res else [],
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
    if progress is not None and read is None and chapters:
        progress(1.0, f"chấm chương {len(chapters)}/{len(chapters)}")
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
