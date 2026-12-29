"""Checks that need the whole volume: drift, flips, repeated notes, doubts of the refine run."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass

from yomiflow.content.bible.model import GROUP, Bible, Edge, edge_key
from yomiflow.content.bible.terms import is_address_term, spelling_key
from yomiflow.engines.lines import (
    parse_notes,
    translator_note_of,
)
from yomiflow.engines.qa.leftovers import plain
from yomiflow.engines.qa.line_checks import QUOTES, Issue, active_glossary, called_words
from yomiflow.engines.qa.pronouns import forbidden_pronouns
from yomiflow.infra.store import repo

GLOSSARY_DRIFT_MIN_SEGMENTS = 3
GLOSSARY_DRIFT_MIN_RATIO = 0.5
BIBLE_SUSPECT_MIN_WARNINGS = 4


def volume_issues(
    segs: list[repo.SegmentRow],
    translations: dict[int, repo.TranslationRow],
    bible: Bible,
    seg_issues: list[Issue],
    named: Collection[str] = (),
) -> list[Issue]:
    """Cross-segment QA warnings: glossary adherence drift and frequently contradicted edges.
    ``named``: pairs ("A→B") another finding already calls suspect."""
    out: list[Issue] = []
    # Glossary adherence across translated, unlocked segments (Trucheman measureGlossaryAdherence).
    active = [
        (s.plain_text, spelling_key(plain(tr.text)))
        for s in segs
        if (tr := translations.get(s.id)) is not None and not tr.human_locked
    ]
    glossary = active_glossary(bible)
    totals = [0] * len(glossary.pairs)
    matches = [0] * len(glossary.pairs)
    targets = [spelling_key(target) for _source, target in glossary.pairs]
    for en, vi_key in active:
        for i in glossary.indexes(en):
            totals[i] += 1
            if targets[i] in vi_key:
                matches[i] += 1
    for (source, target), total, matched in zip(glossary.pairs, totals, matches, strict=True):
        if total >= GLOSSARY_DRIFT_MIN_SEGMENTS and matched / total < GLOSSARY_DRIFT_MIN_RATIO:
            pct = matched * 100 // total
            out.append(
                Issue(
                    None,
                    "warning",
                    "glossary_drift",
                    f"Thuật ngữ trôi: {source} → {target} chỉ khớp {matched}/{total} đoạn ({pct}%)",
                )
            )
    # Edges repeatedly contradicted by the translator often mean the bible edge itself is wrong
    # (sunny-narrator observe_gender / benchmark LN's old senpai-couple edge).
    pair_segs: dict[str, set[int]] = {}
    for iss in seg_issues:
        if iss.code == "pronoun" and iss.segment_id is not None and ":" in iss.message:
            pair = iss.message.split(":", 1)[0].strip()
            pair_segs.setdefault(pair, set()).add(iss.segment_id)
    for pair, sids in sorted(pair_segs.items()):
        if len(sids) >= BIBLE_SUSPECT_MIN_WARNINGS and pair not in named:
            out.append(
                Issue(
                    None,
                    "warning",
                    "bible_suspect",
                    f"Cặp xưng hô {pair} bị dịch khác sổ tay ở {len(sids)} đoạn — "
                    "sổ tay có thể sai, xem cặp này ở trang Sổ tay",
                )
            )
    return out


# Address words by register. A pair the bible has no edge for is translated freely; a switch
# from one register to another between two of its lines (tớ/cậu → anh/em) is drift the
# "pronoun" check cannot see. "em" and "anh" of one pair are one register, so the two sides of
# an anh/em pair never look like a switch; "tôi"/"mình" fit every register and are left out.
ADDRESS_REGISTER = {
    "tớ": "tớ/cậu",
    "cậu": "tớ/cậu",
    "bạn": "tớ/cậu",
    "tao": "tao/mày",
    "mày": "tao/mày",
    "ngươi": "ta/ngươi",
    "ông": "ông/bà",
    "bà": "ông/bà",
    "anh": "anh/chị/em",
    "em": "anh/chị/em",
    "chị": "anh/chị/em",
    "cô": "anh/chị/em",
}
PRONOUN_FLIP_MAX_PER_PAIR = 3


def pronoun_flips(
    segs: list[repo.SegmentRow],
    translations: dict[int, repo.TranslationRow],
    utterances: dict[int, list[repo.UtteranceRow]],
    bible: Bible,
    volume_ordinal: int,
    chapter_ordinal: dict[int, int],
) -> list[Issue]:
    """Pairs without an edge whose address register switches between two lines
    (ADR-0007). Volume-level issues: they need the reading order."""
    last: dict[tuple[str, str], tuple[frozenset[str], list[str]]] = {}
    flagged: Counter[tuple[str, str]] = Counter()
    out: list[Issue] = []
    for seg in segs:
        tr = translations.get(seg.id)
        if tr is None or tr.human_locked or not tr.notes:
            continue
        vi = plain(tr.text)
        speech = [u for u in utterances.get(seg.id, []) if u.kind == "speech"]
        quotes = [q for q in QUOTES.findall(vi) if any(c.isalpha() for c in q)]
        if len(quotes) != len(speech):
            continue  # which quote is whose is unknown; the "utterances" check reports it
        chapter = chapter_ordinal.get(seg.chapter_id, 1)
        for note in parse_notes(tr.notes):
            sp, to = bible.character(note.speaker), bible.character(note.addressee)
            # A group's address follows who is in it (juniors "em", classmates "cậu").
            if note.deviation or sp is None or to is None:
                continue
            to_id = to.id
            if not 1 <= note.utterance <= len(quotes):
                continue
            if bible.effective_edge(sp.id, to_id, (volume_ordinal, chapter, seg.ordinal)):
                continue  # the "pronoun" check compares this pair with its edge
            words = list(dict.fromkeys(forbidden_pronouns(quotes[note.utterance - 1], "", "")))
            registers = frozenset(ADDRESS_REGISTER[w] for w in words if w in ADDRESS_REGISTER)
            if not registers:
                continue
            key = (sp.code, note.addressee)
            before = last.get(key)
            if (
                before is not None
                and not before[0] & registers
                and flagged[key] < PRONOUN_FLIP_MAX_PER_PAIR
            ):
                flagged[key] += 1
                out.append(
                    Issue(
                        None,
                        "warning",
                        "pronoun_flip",
                        f"{sp.code}→{note.addressee}: đổi xưng hô từ “{', '.join(before[1])}” "
                        f"sang “{', '.join(words)}” ở chương {chapter} đoạn {seg.ordinal} mà sổ "
                        "tay chưa ghi cặp xưng hô này — thêm cặp (có mốc nếu quan hệ đổi thật)",
                    )
                )
            last[key] = (registers, words)
    return out


UNRESOLVED_EVENT = "refine.unresolved"


def text_key(text: str) -> str:
    """Identity of one translation text, binding a refine doubt to the line it was about."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def unresolved_issues(
    conn: sqlite3.Connection, volume_id: int, translations: dict[int, repo.TranslationRow]
) -> list[Issue]:
    """Refine doubts (``? [n] reason``) whose line still reads as it did when flagged.

    They live as events, not QA rows, because every QA run swaps the open rows; a new text
    (hand edit, re-translation, a later refine fix) retires the doubt on its own. Each event is
    one reviewed batch ``{"reviewed": {sid: text key}, "doubts": {sid: reason}}``: a later pass
    that read the same text without doubting it retires the doubt, and a re-worded doubt on the
    same text keeps the first reason so a dismissal (fingerprint on the message) still holds.
    """
    latest: dict[int, tuple[str, str]] = {}
    for ev in repo.list_events(conn, volume_id=volume_id, kind=UNRESOLVED_EVENT):
        reviewed, doubts = ev.get("reviewed"), ev.get("doubts")
        if not isinstance(reviewed, dict) or not isinstance(doubts, dict):
            continue
        for raw_sid, key in reviewed.items():
            if not isinstance(key, str) or not str(raw_sid).isdigit():
                continue
            sid = int(raw_sid)  # JSON object keys are strings
            reason = doubts.get(raw_sid)
            if not isinstance(reason, str):
                if sid in latest and latest[sid][1] == key:
                    del latest[sid]  # read again on the same text and found fine
                continue
            if sid not in latest or latest[sid][1] != key:
                latest[sid] = (reason, key)
    out = []
    for sid, (reason, key) in sorted(latest.items()):
        tr = translations.get(sid)
        if tr is not None and not tr.human_locked and text_key(tr.text) == key:
            out.append(
                Issue(
                    sid,
                    "warning",
                    "refine_unresolved",
                    f"Biên tập nghi ngờ nhưng chưa sửa: {reason}",
                )
            )
    return out


# The pronoun message of check_segment, as quoted in a refused edit's attempt error.
_PUSHBACK_RE = re.compile(
    r"([^\s:;]+)→([^\s:;]+): dùng “([^”]+)” nhưng bảng xưng hô là ([^\s/;]+)/([^\s;]+)"
)


@dataclass(frozen=True)
class Pushback:
    """An edge the editor kept trying to word differently (all those edits were refused)."""

    pair: str  # "A→B" as the QA message wrote it
    segments: int
    words: tuple[str, ...]  # what the editor used instead
    self_term: str
    other_term: str

    def reason(self) -> str:
        return (
            f"Biên tập muốn dùng “{', '.join(self.words)}” ở {self.segments} đoạn nhưng sổ tay "
            f"ghi {self.self_term}/{self.other_term}"
        )


def refine_pushback(conn: sqlite3.Connection, volume_id: int, bible: Bible) -> dict[str, Pushback]:
    """Edges (by ``edge_key``) whose words the editor contradicted on many lines.

    A refused edit leaves the stored line as it was, so the stored-text audit ("bible_suspect"
    above) never sees it: only the attempt log does. An edit is counted only while the edge
    still has the words it was refused for, so changing the edge retires the warning; edges
    the user pinned or worded are their decision and are not second-guessed.
    """
    rows = conn.execute(
        "SELECT a.segment_id, a.error, v.ordinal, c.ordinal, s.ordinal "
        "FROM translation_attempt a JOIN segment s ON s.id = a.segment_id "
        "JOIN chapter c ON c.id = s.chapter_id JOIN volume v ON v.id = s.volume_id "
        "WHERE s.volume_id = ? AND a.valid = 0 AND a.error LIKE 'refine: QA kém hơn%'",
        (volume_id,),
    ).fetchall()
    segs: dict[str, set[int]] = {}
    words: dict[str, dict[str, None]] = {}
    found: dict[str, tuple[str, Edge]] = {}
    for sid, error, vol_ord, ch_ord, seg_ord in rows:
        for m in _PUSHBACK_RE.finditer(error or ""):
            src_ref, dst_ref, used, self_term, other_term = m.groups()
            sp = bible.character(src_ref)
            to = None if dst_ref == "*group" else bible.character(dst_ref)
            if sp is None or (to is None and dst_ref != "*group"):
                continue
            # The edge in force at that line, as the QA message was built from: a pair with
            # several anchored edges must not blame the one that did not govern the line.
            e = bible.effective_edge(sp.id, to.id if to else GROUP, (vol_ord, ch_ord, seg_ord))
            if (
                e is None
                or (e.self_term, e.other_term) != (self_term, other_term)
                or e.status == "pinned"
                or e.terms_from == "user"
            ):
                continue
            key = edge_key(e)
            segs.setdefault(key, set()).add(int(sid))
            words.setdefault(key, {}).update(dict.fromkeys(used.split(", ")))
            found[key] = (f"{src_ref}→{dst_ref}", e)
    return {
        key: Pushback(pair, len(segs[key]), tuple(words[key]), e.self_term, e.other_term)
        for key, (pair, e) in sorted(found.items())
        if len(segs[key]) >= BIBLE_SUSPECT_MIN_WARNINGS
    }


# Below this share the pair speaks both ways: a mood or a turn in the story, not a wrong entry.
SPOKEN_PAIR_MIN_SHARE = 0.8


@dataclass(frozen=True)
class SpokenPair:
    """Another pair of words the translation uses on purpose nearly every time an edge speaks."""

    pair: str  # "A→B" as the pronoun check writes it
    self_term: str
    other_term: str
    lines: int  # lines that speak so
    total: int  # lines of the edge whose words are its own or these
    noted: str  # the notebook's pair, "tao/mày"


def _meant_pair(deviation: str | None) -> tuple[str, str] | None:
    """The two words of a ``|p=tôi/cậu`` mark, None for anything else a model writes there."""
    words = [w.strip().lower() for w in re.split(r"[/,]", deviation or "")]
    return (words[0], words[1]) if len(words) == 2 and all(map(is_address_term, words)) else None


def spoken_pairs(conn: sqlite3.Connection, volume_id: int, bible: Bible) -> dict[str, SpokenPair]:
    """Edges (by ``edge_key``) the translation overrules on purpose, and the pair it uses.

    The marks name the pair; the text decides. A line counts for the pair when its words are
    that pair's and not the notebook's, against it the other way round, marked or not. Edges the
    user pinned or worded are their decision; lines they edited are not the model's voice.
    """
    marked = conn.execute(
        "SELECT count(*) FROM translation t JOIN segment s ON s.id = t.segment_id "
        "WHERE s.volume_id = ? AND t.human_locked = 0 AND t.notes LIKE '%|p=%'",
        (volume_id,),
    ).fetchone()[0]
    if marked < BIBLE_SUSPECT_MIN_WARNINGS:
        return {}  # most volumes: spare the address page from loading every line
    volume = repo.get_volume(conn, volume_id)
    chapters = {c.id: c.ordinal for c in repo.list_chapters(conn, volume_id)}
    segs = repo.list_segments(conn, volume_id=volume_id)
    ids = [s.id for s in segs]
    translations = repo.get_translations(conn, ids)
    speech: dict[int, list[str]] = {}
    for u in repo.list_utterances(conn, ids):
        if u.kind == "speech":
            speech.setdefault(u.segment_id, []).append(u.text)

    said: dict[str, list[tuple[int, str, str | None, dict[int, set[str]]]]] = {}
    meant: dict[str, dict[tuple[str, str], set[int]]] = {}
    found: dict[str, tuple[str, Edge]] = {}
    for seg in segs:
        tr = translations.get(seg.id)
        if tr is None or tr.human_locked or not tr.notes:
            continue
        quotes = [q for q in QUOTES.findall(plain(tr.text)) if any(c.isalpha() for c in q)]
        originals = speech.get(seg.id, [])
        if len(quotes) != len(originals):
            continue  # which quote is whose is unknown
        at = (volume.ordinal, chapters.get(seg.chapter_id, 1), seg.ordinal)
        for note in parse_notes(tr.notes):
            sp, to = bible.character(note.speaker), bible.character(note.addressee)
            if sp is None or (to is None and note.addressee != "*group"):
                continue
            dst = to.id if to else GROUP
            e = bible.effective_edge(sp.id, dst, at)
            if (
                e is None
                or e.status == "pinned"
                or e.terms_from == "user"
                or not 1 <= note.utterance <= len(quotes)
            ):
                continue
            key = edge_key(e)
            found[key] = (f"{sp.code}→{note.addressee}", e)
            original = originals[note.utterance - 1] if volume.source_lang != "ja" else None
            also = called_words(bible, sp.id, dst, at, original or "")
            said.setdefault(key, []).append((seg.id, quotes[note.utterance - 1], original, also))
            if (words := _meant_pair(note.deviation)) is not None:
                meant.setdefault(key, {}).setdefault(words, set()).add(seg.id)

    out: dict[str, SpokenPair] = {}
    for key, candidates in sorted(meant.items()):
        pair, e = found[key]
        noted = f"{e.self_term}/{e.other_term}"
        # Not only the pair marked most: weak models mark a mood and leave the usual words bare.
        for (mine, theirs), marks in candidates.items():
            if len(marks) < BIBLE_SUSPECT_MIN_WARNINGS or f"{mine}/{theirs}" == noted.lower():
                continue
            against: set[int] = set()  # one quote in other words speaks for its whole line
            every: set[int] = set()
            for sid, quote, original, also in said[key]:
                off_table = forbidden_pronouns(quote, e.self_term, e.other_term, original, also)
                off_pair = forbidden_pronouns(quote, mine, theirs, original, also)
                if off_table or off_pair:
                    every.add(sid)
                    if off_pair:
                        against.add(sid)
            ours = every - against
            if len(ours) < max(BIBLE_SUSPECT_MIN_WARNINGS, SPOKEN_PAIR_MIN_SHARE * len(every)):
                continue
            if key not in out or len(ours) > out[key].lines:
                out[key] = SpokenPair(pair, mine, theirs, len(ours), len(every), noted)
    return out


TN_DUP = "translator_note_dup"


def translator_note_dupes(
    segs: list[repo.SegmentRow],
    translations: dict[int, repo.TranslationRow],
    chapters: dict[int, int],
) -> list[Issue]:
    """Lines whose note repeats, word for word, a note of an earlier line of the volume: the
    reader saw it already (the model explains the same food in every chapter). ``chapters``
    maps chapter id to ordinal, to name the first line the way the editor shows it."""
    first: dict[str, repo.SegmentRow] = {}
    out: list[Issue] = []
    for s in segs:  # reading order
        tr = translations.get(s.id)
        note = translator_note_of(tr.notes) if tr is not None else None
        if note is None:
            continue
        key = " ".join(note.casefold().split()).rstrip(".!…")
        if (seen := first.get(key)) is not None:
            out.append(
                Issue(
                    s.id,
                    "warning",
                    TN_DUP,
                    "Chú thích của người dịch lặp lại chú thích ở chương "
                    f"{chapters.get(seen.chapter_id, 1)} đoạn {seen.ordinal}: “{note[:60]}”",
                )
            )
        else:
            first[key] = s
    return out
