"""Lines of a volume: list, edit by hand, restore an attempt, unlock."""

from __future__ import annotations

import sqlite3
import unicodedata
from collections.abc import Collection
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from yomiflow.content.segment.placeholder import Skeleton
from yomiflow.engines.lines import translator_note_of
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.audit import load_review_report
from yomiflow.engines.translate.choices import (
    APPLIED_EVENT,
    DISMISSED_EVENT,
    UNDONE_EVENT,
    AppliedBatch,
    AppliedLine,
    undoable_batch,
)
from yomiflow.engines.translate.reading import Kind, ReadFinding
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
    query: str | None = None,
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
    if query and (needle := unicodedata.normalize("NFC", query.strip()).casefold()):
        views = [
            v
            for v in views
            if needle in v.segment.plain_text.casefold()
            or (v.translation and needle in Skeleton(v.translation.text).plain.casefold())
        ]
    return views


def _one_view(conn: sqlite3.Connection, seg: repo.SegmentRow) -> SegmentView:
    return _segment_views(conn, seg.volume_id, [seg])[0]


def _write_by_hand(
    conn: sqlite3.Connection, seg: repo.SegmentRow, text: str, *, seen: str | None = None
) -> None:
    try:
        check_hand_edit(seg.source_text, text)
    except HandEditError as exc:
        raise SegmentEditError(str(exc)) from exc  # its code goes along with the cause
    # One transaction: a reimport archiving the volume between the check and the write would
    # let an old window seed a series override from a replaced volume.
    with transaction(conn):
        repo.require_active(conn, seg.volume_id)
        now = repo.get_translations(conn, [seg.id]).get(seg.id)
        if seen is not None and repo.nfc(seen) != (now.text if now is not None else ""):
            raise coded(
                StoreError("dòng này vừa được ghi lại ở nơi khác; bản sửa của bạn chưa được lưu"),
                "line_changed",
            )
        repo.set_human_translation(conn, segment_id=seg.id, text=text)
        run_qa(conn, seg.volume_id, segment_ids=[seg.id])


def edit_segment(
    settings: Settings, segment_id: int, text: str, *, seen: str | None = None
) -> SegmentView:
    """A hand edit: validated against the placeholders, then locked against machine writes.

    ``seen``: the stored text the reader had before them ("" for none). Refused when the line
    reads differently by now, or an old window would undo a newer edit unseen."""
    # Read back before anyone else can write: the window goes on from the text it saved.
    with open_db(settings.db_path) as conn, transaction(conn):
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, text.strip(), seen=seen)
        return _one_view(conn, seg)


def _review_changed() -> StoreError:
    return coded(
        StoreError("danh sách lỗi đã đổi sau một lượt tổng duyệt mới; xem lại rồi áp dụng"),
        "review_changed",
    )


def apply_suggestion(
    settings: Settings,
    volume_id: int,
    segment_id: int,
    kind: Kind,
    line_hash: str,
    *,
    suggestion: str | None = None,
) -> SegmentView:
    """Take the line the AI review suggests: a hand edit, as the reader chose it.

    The text comes from the stored report, and only while the line is as the review read it: an
    old window must not put a suggestion over a newer translation or the reader's own words.
    ``suggestion``: the text the reader saw; a newer review may suggest another one."""
    with open_db(settings.db_path) as conn, transaction(conn):
        report = load_review_report(conn, volume_id).report
        read = report.read if report is not None else None
        for f in read.findings if read is not None else []:
            if (f.segment_id, f.kind, f.line_hash) == (segment_id, kind, line_hash):
                if suggestion is not None and suggestion != f.suggestion:
                    raise _review_changed()
                seg = repo.get_segment(conn, segment_id)
                _write_by_hand(conn, seg, f.suggestion)
                return _one_view(conn, seg)
    raise coded(
        StoreError("câu đề nghị không còn dùng được: dòng này đã đổi sau khi tổng duyệt đọc"),
        "review_line_changed",
    )


class BulkApplied(BaseModel):
    applied: int
    left_to_choose: int  # lines whose findings do not agree on one suggestion
    refused: int  # lines whose suggestion would break their tags


class BulkUndone(BaseModel):
    restored: int
    kept: int  # edited since the apply: left as they are


def apply_suggestions(
    settings: Settings, volume_id: int, kinds: Collection[Kind], ran_at: str
) -> BulkApplied:
    """Take the suggested line of every shown finding of ``kinds``, as hand edits, in one go.

    A line whose findings do not all suggest the same text is left to the reader: taking one
    rewrites and locks the whole line, so the others would leave the list unseen.
    ``ran_at`` is the report the reader is looking at; another one may suggest other text."""
    lines: list[AppliedLine] = []
    left = refused = 0
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.require_active(conn, volume_id)
        report = load_review_report(conn, volume_id).report
        if report is None or report.read is None or report.ran_at != ran_at:
            raise _review_changed()
        by_line: dict[int, list[ReadFinding]] = {}
        for f in report.read.findings:
            by_line.setdefault(f.segment_id, []).append(f)
        for segment_id, found in by_line.items():
            if not any(f.kind in kinds and f.suggestion for f in found):
                continue
            if len({f.suggestion for f in found}) > 1:
                left += 1
                continue
            seg = repo.get_segment(conn, segment_id)
            try:
                check_hand_edit(seg.source_text, found[0].suggestion)
            except HandEditError:
                refused += 1
                continue
            before = repo.get_translations(conn, [segment_id])[segment_id]
            override = repo.override_text(conn, segment_id)
            repo.set_human_translation(conn, segment_id=segment_id, text=found[0].suggestion)
            written = repo.get_translations(conn, [segment_id])[segment_id]
            lines.append(AppliedLine(before=before, written=written, override=override))
        if lines:
            batch = AppliedBatch(batch_id=uuid4().hex, lines=lines)
            repo.add_event(
                conn, volume_id=volume_id, kind=APPLIED_EVENT, payload=batch.model_dump()
            )
            run_qa(conn, volume_id, segment_ids=[x.written.segment_id for x in lines])
    return BulkApplied(applied=len(lines), left_to_choose=left, refused=refused)


def undo_suggestions(settings: Settings, volume_id: int, batch_id: str) -> BulkUndone:
    """Give back the lines an "apply all" replaced, except those edited since."""
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.require_active(conn, volume_id)
        found = undoable_batch(conn, volume_id)
        if found is None or found[0].batch_id != batch_id:
            raise coded(StoreError("lượt áp dụng này không còn hoàn tác được"), "review_batch_gone")
        batch = found[0]
        # Newest first: two lines with the same source share one remembered hand edit.
        restored = [
            x.written.segment_id
            for x in reversed(batch.lines)
            if repo.take_back_hand_edit(
                conn, written=x.written, before=x.before, override_before=x.override
            )
        ]
        repo.add_event(conn, volume_id=volume_id, kind=UNDONE_EVENT, payload={"batch_id": batch_id})
        run_qa(conn, volume_id, segment_ids=restored)
    return BulkUndone(restored=len(restored), kept=len(batch.lines) - len(restored))


def dismiss_finding(
    settings: Settings,
    volume_id: int,
    segment_id: int,
    kind: Kind,
    line_hash: str,
    *,
    dismissed: bool = True,
) -> None:
    """Leave a false alarm out of the shown report (``dismissed=False`` brings it back)."""
    key = (segment_id, kind, line_hash)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.require_active(conn, volume_id)
        if dismissed:
            report = load_review_report(conn, volume_id).report
            read = report.read if report is not None else None
            shown = read.findings if read is not None else []
            if not any((f.segment_id, f.kind, f.line_hash) == key for f in shown):
                raise coded(
                    StoreError(
                        "câu đề nghị không còn dùng được: dòng này đã đổi sau khi tổng duyệt đọc"
                    ),
                    "review_line_changed",
                )
        payload = {"segment_id": segment_id, "kind": kind, "line_hash": line_hash}
        repo.add_event(
            conn,
            volume_id=volume_id,
            kind=DISMISSED_EVENT,
            payload=payload | {"dismissed": dismissed},
        )


def restore_attempt(
    settings: Settings, segment_id: int, attempt_id: int, *, seen: str | None = None
) -> SegmentView:
    """A restore is a hand edit: it locks the segment like any other choice of yours, and
    ``seen`` guards it as in :func:`edit_segment`."""
    with open_db(settings.db_path) as conn, transaction(conn):
        seg = repo.get_segment(conn, segment_id)
        _write_by_hand(conn, seg, repo.get_attempt(conn, segment_id, attempt_id).text, seen=seen)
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
