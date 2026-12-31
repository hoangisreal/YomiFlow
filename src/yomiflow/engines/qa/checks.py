"""Automatic QA: leftovers, length, repetition, placeholders, utterances, pronouns, glossary.

QA only reports into the inbox (``qa_issue``); it never edits a translation. The pronoun check is
negative: it flags pronouns the effective edge forbids and ignores dropped pronouns and
third-person forms ("anh ấy", "cô ta", "hắn").
"""

from __future__ import annotations

import sqlite3

from yomiflow.content.bible.io import load_bible
from yomiflow.engines.qa.leftovers import allowed_words
from yomiflow.engines.qa.line_checks import LOST_TEXT, Issue, active_glossary, check_segment
from yomiflow.engines.qa.volume_checks import (
    pronoun_flips,
    refine_pushback,
    spoken_pairs,
    translator_note_dupes,
    unresolved_issues,
    volume_issues,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction

# Style checks a reader may switch off per series (repo.set_qa_rule). The rest guard the book
# itself (broken placeholders, untranslated, echoed or stale lines, hand-edit conflicts) and stay
# on; a deliberate English line is taught with "always keep" instead. Switches only filter the
# findings list: refine's regression guard (regressions) still refuses edits that slip on them.
SWITCHABLE_CODES = frozenset(
    {
        "english",
        "japanese",
        "pronoun",
        "pronoun_flip",
        "role_swap",
        "quotes",
        "utterances",
        "repeat",
        "length",
        "glossary",
        "glossary_drift",
        "bible_suspect",
    }
)


CHECKED_EVENT = "qa.checked"  # the whole volume, by whatever command or job


def run_qa(
    conn: sqlite3.Connection, volume_id: int, *, segment_ids: list[int] | None = None
) -> list[Issue]:
    """Check a volume, or some of its lines, and store the findings."""
    # The write lock from the first read on: a line edited while a long book is looked at got the
    # findings of its old text back. A second at most, and only other writers wait.
    with transaction(conn):
        issues = _run_qa(conn, volume_id, segment_ids)
        if segment_ids is None:
            repo.replace_event(conn, volume_id=volume_id, kind=CHECKED_EVENT, payload={})
        return issues


def _run_qa(conn: sqlite3.Connection, volume_id: int, segment_ids: list[int] | None) -> list[Issue]:
    volume = repo.get_volume(conn, volume_id)
    bible = load_bible(conn, volume.series_id)
    chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, volume_id)}
    segs = repo.list_segments(conn, volume_id=volume_id)
    if segment_ids is not None:
        wanted = set(segment_ids)
        segs = [s for s in segs if s.id in wanted]
    ids = [s.id for s in segs]
    translations = repo.get_translations(conn, ids)
    utts: dict[int, list[repo.UtteranceRow]] = {}
    for u in repo.list_utterances(conn, ids):
        utts.setdefault(u.segment_id, []).append(u)
    allowed = allowed_words(bible)
    glossary = active_glossary(bible)
    failures = repo.last_failures(conn, volume_id)
    issues: list[Issue] = []
    for s in segs:
        if not any(ch.isalpha() for ch in s.plain_text):
            continue
        issues += check_segment(
            s,
            translations.get(s.id),
            utts.get(s.id, []),
            bible,
            volume.ordinal,
            chapters,
            allowed,
            glossary,
            volume.source_lang,
            failures.get(s.id),
        )
    issues += unresolved_issues(conn, volume_id, translations)
    if bible.translator_notes:
        # A repeat is judged against the whole volume even when only some lines are rechecked.
        every = segs if segment_ids is None else repo.list_segments(conn, volume_id=volume_id)
        every_tr = (
            translations
            if segment_ids is None
            else repo.get_translations(conn, [s.id for s in every])
        )
        checked = {s.id for s in segs}
        issues += [
            i for i in translator_note_dupes(every, every_tr, chapters) if i.segment_id in checked
        ]
    if segment_ids is None:
        # One finding per pair: the one that names the words to use says the most.
        spoken = spoken_pairs(conn, volume_id, bible)
        issues += volume_issues(
            segs, translations, bible, issues, {p.pair for p in spoken.values()}
        )
        issues += pronoun_flips(segs, translations, utts, bible, volume.ordinal, chapters)
        issues += [
            Issue(
                None,
                "warning",
                "bible_suspect",
                # No counts: a dismissal is bound to this text and must outlive one more line.
                # "chủ ý": the app reads "… cố ý dùng …" back as a line's own "deviation" note.
                f"Cặp xưng hô {p.pair}: bản dịch chủ ý dùng {p.self_term}/{p.other_term} trong "
                f"hầu hết lời thoại nhưng sổ tay ghi {p.noted} — sổ tay có thể sai, xem cặp này "
                "ở trang Sổ tay",
            )
            for p in spoken.values()
        ]
        issues += [
            Issue(
                None,
                "warning",
                "bible_suspect",
                f"Cặp xưng hô {p.pair}: {p.reason()} — sổ tay có thể sai, xem cặp này ở trang "
                "Sổ tay",
            )
            for key, p in refine_pushback(conn, volume_id, bible).items()
            if key not in spoken
        ]
    # Last, so checks that read earlier findings (volume_issues) still see them.
    off = repo.qa_rules_off(conn, volume.series_id) & SWITCHABLE_CODES
    # One finding for a line with text missing, not three: its counts are off for that reason.
    lost = {i.segment_id for i in issues if i.code == LOST_TEXT}
    issues = [
        i
        for i in issues
        if i.code not in off and not (i.segment_id in lost and i.code in ("utterances", "length"))
    ]
    repo.replace_qa_issues(
        conn,
        volume_id=volume_id,
        issues=[(i.segment_id, i.severity, i.code, i.message) for i in issues],
        segment_ids=segment_ids,
        checked={sid: t.text for sid, t in translations.items()},
    )
    return issues
