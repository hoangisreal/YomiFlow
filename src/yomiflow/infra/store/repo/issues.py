"""QA findings and the checks a volume has switched off."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.repo.rows import QaIssueRow, SegmentRow, id_marks, one_row
from yomiflow.infra.store.repo.segments import get_segment


def carry_dismissals(
    conn: sqlite3.Connection, *, from_segment: int, to_segment: int, text: str
) -> None:
    """Dismissed QA findings on carried text stay dismissed on the new segment."""
    rows = conn.execute(
        "SELECT severity, code, message FROM qa_issue WHERE segment_id = ? AND resolved = 1",
        (from_segment,),
    ).fetchall()
    volume_id = get_segment(conn, to_segment).volume_id
    for r in rows:
        conn.execute(
            "INSERT INTO qa_issue "
            "(volume_id, segment_id, severity, code, message, resolved, fingerprint) "
            "VALUES (?, ?, ?, ?, ?, 1, ?)",
            (
                volume_id,
                to_segment,
                r["severity"],
                r["code"],
                r["message"],
                _qa_fingerprint(to_segment, r["code"], r["message"], text),
            ),
        )


def carry_volume_dismissals(conn: sqlite3.Connection, *, from_volume: int, to_volume: int) -> None:
    """Dismissed findings about a whole volume stay dismissed on the one that replaces it."""
    conn.execute(
        "INSERT INTO qa_issue (volume_id, severity, code, message, resolved, fingerprint) "
        "SELECT ?, severity, code, message, 1, fingerprint FROM qa_issue "
        "WHERE volume_id = ? AND segment_id IS NULL AND resolved = 1",
        (to_volume, from_volume),
    )


# ------------------------------------------------------------------ QA inbox
def clear_qa_issues(
    conn: sqlite3.Connection, *, volume_id: int, segment_ids: Sequence[int], whole: bool
) -> None:
    """Forget the findings, dismissed ones too, about lines that have no translation any more;
    ``whole``: and those about the volume."""
    conn.execute(
        "DELETE FROM qa_issue WHERE volume_id = ? AND segment_id IN "
        "(SELECT value FROM json_each(?)) "
        "AND segment_id NOT IN (SELECT segment_id FROM translation)",
        (volume_id, id_marks(segment_ids)),
    )
    if whole:
        conn.execute(
            "DELETE FROM qa_issue WHERE volume_id = ? AND segment_id IS NULL", (volume_id,)
        )


def qa_rules_off(conn: sqlite3.Connection, series_id: int) -> frozenset[str]:
    """QA check codes the reader switched off for this series."""
    rows = conn.execute("SELECT code FROM qa_rule_off WHERE series_id = ?", (series_id,))
    return frozenset(str(r["code"]) for r in rows)


def set_qa_rule(conn: sqlite3.Connection, series_id: int, code: str, *, on: bool) -> None:
    if on:
        conn.execute("DELETE FROM qa_rule_off WHERE series_id = ? AND code = ?", (series_id, code))
    else:
        conn.execute(
            "INSERT OR IGNORE INTO qa_rule_off (series_id, code) VALUES (?, ?)", (series_id, code)
        )


def replace_qa_issues(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    issues: Iterable[tuple[int | None, str, str, str]],
    segment_ids: Sequence[int] | None = None,
    checked: Mapping[int, str] | None = None,
) -> int:
    """Swap the open issues of a volume (or of some segments) for a fresh QA run's findings.

    ``checked`` maps segment id → the translation text QA looked at; without it the current text
    is read. A finding the user dismissed on that same text is not inserted again.
    """
    count = 0
    with transaction(conn):
        whole = {
            (r["code"], _uncounted(r["message"]))
            for r in conn.execute(
                "SELECT code, message FROM qa_issue "
                "WHERE volume_id = ? AND segment_id IS NULL AND resolved = 1",
                (volume_id,),
            )
        }
        if segment_ids is None:
            conn.execute("DELETE FROM qa_issue WHERE volume_id = ? AND resolved = 0", (volume_id,))
        else:
            conn.execute(
                "DELETE FROM qa_issue WHERE resolved = 0 "
                "AND segment_id IN (SELECT value FROM json_each(?))",
                (id_marks(segment_ids),),
            )
        for segment_id, severity, code, message in issues:
            if segment_id is None and (code, _uncounted(message)) in whole:
                continue
            if checked is not None and segment_id is not None and segment_id in checked:
                text: str | None = checked[segment_id]
            else:
                text = _translation_text(conn, segment_id)
            fp = _qa_fingerprint(segment_id, code, message, text)
            if fp is not None:
                dismissed = conn.execute(
                    "SELECT 1 FROM qa_issue "
                    "WHERE volume_id = ? AND fingerprint = ? AND resolved = 1",
                    (volume_id, fp),
                ).fetchone()
                if dismissed is not None:
                    continue  # the user already dismissed this exact finding on this exact text
            conn.execute(
                "INSERT INTO qa_issue "
                "(volume_id, segment_id, severity, code, message, fingerprint) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (volume_id, segment_id, severity, code, message, fp),
            )
            count += 1
    return count


# Not the place "chương 12 đoạn 3".
_LINE_COUNT = re.compile(r"(?<!chương )(?<!\d)\d+(?:/\d+)? đoạn(?: \(\d+%\))?")


def _uncounted(message: str) -> str:
    """A finding about the whole volume without how many lines it counted: one more line, or a
    line edited since, does not make it another finding."""
    return _LINE_COUNT.sub("", message)


def _translation_text(conn: sqlite3.Connection, segment_id: int | None) -> str | None:
    if segment_id is None:
        return None
    row = conn.execute(
        "SELECT text FROM translation WHERE segment_id = ?", (segment_id,)
    ).fetchone()
    return str(row["text"]) if row is not None else None


def _qa_fingerprint(
    segment_id: int | None, code: str, message: str, text: str | None
) -> str | None:
    """Identity of a finding on one translation text; a new text makes it a new finding.

    None (never suppressed) without a translation: dismissing "untranslated" must not hide the
    segment again after a later re-translation fails and leaves it in English.
    """
    if segment_id is None:
        # Volume-level audits (glossary_drift, bible_suspect): see also ``_uncounted``.
        return hashlib.sha256("\x1f".join(("vol", code, message)).encode()).hexdigest()[:32]
    if text is None:
        return None
    parts = (str(segment_id), code, message, text)
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


_ISSUE_ORDER = (
    "ORDER BY CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, segment_id"
)


def list_qa_issues(
    conn: sqlite3.Connection,
    *,
    volume_id: int,
    include_resolved: bool = False,
    segment_ids: Sequence[int] | None = None,
) -> list[QaIssueRow]:
    """A volume's issues (open ones unless ``include_resolved``); ``segment_ids`` narrows them
    to some lines without reading the rest."""
    ids = None if segment_ids is None else json.dumps(list(segment_ids))
    rows = conn.execute(
        "SELECT id, volume_id, segment_id, severity, code, message, resolved, created_at "
        "FROM qa_issue WHERE volume_id = ? AND (? OR resolved = 0) "
        "AND (? IS NULL OR segment_id IN (SELECT value FROM json_each(?))) " + _ISSUE_ORDER,
        (volume_id, int(include_resolved), ids, ids),
    ).fetchall()
    return [QaIssueRow(**dict(r)) for r in rows]


def get_qa_issue(conn: sqlite3.Connection, issue_id: int) -> QaIssueRow:
    row = conn.execute(
        "SELECT id, volume_id, segment_id, severity, code, message, resolved, created_at "
        "FROM qa_issue WHERE id = ?",
        (issue_id,),
    ).fetchone()
    return QaIssueRow(**dict(one_row(row, f"lỗi QA {issue_id}")))


def filter_qa_issues(
    issues: Sequence[QaIssueRow],
    segments: Mapping[int, SegmentRow],
    *,
    severity: str = "",
    code: str = "",
    chapter_id: int | None = None,
) -> list[QaIssueRow]:
    """Open issues narrowed by severity, code and chapter (an empty value means any)."""
    out = []
    for i in issues:
        seg = segments.get(i.segment_id) if i.segment_id is not None else None
        if severity and i.severity != severity:
            continue
        if code and i.code != code:
            continue
        if chapter_id is not None and (seg is None or seg.chapter_id != chapter_id):
            continue
        out.append(i)
    return out


def resolve_qa_issue(conn: sqlite3.Connection, issue_id: int) -> None:
    row = conn.execute(
        "SELECT segment_id, code, message, fingerprint FROM qa_issue WHERE id = ?", (issue_id,)
    ).fetchone()
    if row is None:
        return
    fp = row["fingerprint"]
    if fp is None:  # stored before migration 0003: anchor the dismissal on the current text
        seg = row["segment_id"]
        fp = _qa_fingerprint(seg, row["code"], row["message"], _translation_text(conn, seg))
    conn.execute("UPDATE qa_issue SET resolved = 1, fingerprint = ? WHERE id = ?", (fp, issue_id))
