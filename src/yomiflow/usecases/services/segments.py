"""Lines of a volume: list, edit by hand, restore an attempt, unlock."""

from __future__ import annotations

import sqlite3
from typing import Literal

from pydantic import BaseModel

from yomiflow.engines.lines import translator_note_of
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.reading import Kind
from yomiflow.engines.translate.reviewer import load_review_report
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.hand_edit import HandEditError, check_hand_edit


class SegmentEditError(ValueError):
    """The text breaks the segment's placeholders, so it could not be written into the book."""


class SegmentView(BaseModel):
    segment: repo.SegmentRow
    translation: repo.TranslationRow | None
    issues: list[repo.QaIssueRow]  # open ones
    translator_note: str | None = None  # read out of translation.notes (ADR-0019)


def _segment_views(
    conn: sqlite3.Connection, volume_id: int, segs: list[repo.SegmentRow]
) -> list[SegmentView]:
    trs = repo.get_translations(conn, [s.id for s in segs])
    issues: dict[int, list[repo.QaIssueRow]] = {}
    # A few lines (one edit, a page of issues) read only their own issues.
    few = [s.id for s in segs] if len(segs) <= 500 else None
    for i in repo.list_qa_issues(conn, volume_id=volume_id, segment_ids=few):
        if i.segment_id is not None:
            issues.setdefault(i.segment_id, []).append(i)
    return [
        SegmentView(
            segment=s,
            translation=(tr := trs.get(s.id)),
            issues=issues.get(s.id, []),
            translator_note=translator_note_of(tr.notes) if tr is not None else None,
        )
        for s in segs
    ]


LineStatus = Literal["untranslated", "machine", "hand"]


def _status_of(view: SegmentView) -> LineStatus:
    tr = view.translation
    return "untranslated" if tr is None else "hand" if tr.human_locked else "machine"


def list_segment_views(
    settings: Settings,
    volume_id: int,
    *,
    chapter_id: int | None = None,
    issue_code: str | None = None,
    status: LineStatus | None = None,
) -> list[SegmentView]:
    """A volume's (or chapter's) lines; ``issue_code`` keeps lines with that open QA issue,
    ``status`` lines not yet translated, machine-translated or edited by hand."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        if chapter_id is not None and repo.get_chapter(conn, chapter_id).volume_id != volume_id:
            raise NotFoundError(f"chương {chapter_id} của tập {volume_id}")
        segs = (
            repo.list_segments(conn, chapter_id=chapter_id)
            if chapter_id is not None
            else repo.list_segments(conn, volume_id=volume_id)
        )
        views = _segment_views(conn, volume_id, segs)
    if issue_code:
        views = [v for v in views if any(i.code == issue_code for i in v.issues)]
    if status:
        views = [v for v in views if _status_of(v) == status]
    return views


def _one_view(conn: sqlite3.Connection, seg: repo.SegmentRow) -> SegmentView:
    return _segment_views(conn, seg.volume_id, [seg])[0]


def _write_by_hand(conn: sqlite3.Connection, seg: repo.SegmentRow, text: str) -> None:
    try:
        check_hand_edit(seg.source_text, text)
    except HandEditError as exc:
        raise SegmentEditError(str(exc)) from exc  # its code goes along with the cause
    # One transaction: a reimport archiving the volume between the check and the write would
    # let an old window seed a series override from a replaced volume.
    with transaction(conn):
        repo.require_active(conn, seg.volume_id)
        repo.set_human_translation(conn, segment_id=seg.id, text=text)
        run_qa(conn, seg.volume_id, segment_ids=[seg.id])


def edit_segment(settings: Settings, segment_id: int, text: str) -> SegmentView:
    """A hand edit: validated against the placeholders, then locked against machine writes."""
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, text.strip())
        return _one_view(conn, seg)


def apply_suggestion(
    settings: Settings, volume_id: int, segment_id: int, kind: Kind, line_hash: str
) -> SegmentView:
    """Take the line the AI review suggests: a hand edit, as the reader chose it.

    The text comes from the stored report, and only while the line is as the review read it: an
    old window must not put a suggestion over a newer translation or the reader's own words."""
    with open_db(settings.db_path) as conn, transaction(conn):
        report = load_review_report(conn, volume_id).report
        read = report.read if report is not None else None
        for f in read.findings if read is not None else []:
            if (f.segment_id, f.kind, f.line_hash) == (segment_id, kind, line_hash):
                seg = repo.get_segment(conn, segment_id)
                _write_by_hand(conn, seg, f.suggestion)
                return _one_view(conn, seg)
    raise coded(
        StoreError("câu đề nghị không còn dùng được: dòng này đã đổi sau khi tổng duyệt đọc"),
        "review_line_changed",
    )


def restore_attempt(settings: Settings, segment_id: int, attempt_id: int) -> SegmentView:
    """A restore is a hand edit: it locks the segment like any other choice of yours."""
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, repo.get_attempt(conn, segment_id, attempt_id).text)
        return _one_view(conn, seg)


def unlock_segment(settings: Settings, segment_id: int) -> SegmentView:
    with open_db(settings.db_path) as conn:
        seg = repo.get_segment(conn, segment_id)
        # Unlocking drops the series-wide override that later volumes rely on: only from the
        # active volume, not from an old window on a replaced one.
        with transaction(conn):
            repo.require_active(conn, seg.volume_id)
            repo.unlock_translation(conn, segment_id=segment_id)
        return _one_view(conn, seg)


def segment_attempts(settings: Settings, segment_id: int) -> list[repo.AttemptRow]:
    with open_db(settings.db_path) as conn:
        repo.get_segment(conn, segment_id)
        return repo.list_attempts(conn, segment_id)
