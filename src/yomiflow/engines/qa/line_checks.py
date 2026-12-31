"""Checks of one translated line, and the guard that refuses an edit adding a finding."""

from __future__ import annotations

import dataclasses
import functools
import re
from collections import Counter
from dataclasses import dataclass

from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.bible.model import GROUP, Bible, Character, Edge
from yomiflow.content.bible.terms import spelling_key
from yomiflow.content.segment.structure import SPEECH_QUOTES
from yomiflow.engines.lines import (
    TRANSLATOR_NOTE_MAX_WORDS,
    Note,
    check_line,
    leaked_codes,
    lost_text,
    parse_notes,
    speech_tags,
    translator_note_of,
)
from yomiflow.engines.qa.leftovers import (
    english_leftovers,
    is_echo,
    is_japanese_echo,
    japanese_leftovers,
    keep_phrases,
    plain,
    without_kept,
)
from yomiflow.engines.qa.pronouns import forbidden_pronouns, sentences
from yomiflow.infra.store import repo
from yomiflow.shared.source_lang import strip_ruby

# The segmenter's own pattern (incl. British ‘…’): a translation that keeps the source's quote
# style must count as many lines as the segmenter found, or the pronoun checks are skipped.
QUOTES = SPEECH_QUOTES
_REPEAT = re.compile(r"\b(\w+)(?:\s+\1\b){3,}", re.IGNORECASE | re.UNICODE)
# "Oh no no no no", "No, no, no!": the source repeats a word itself, so the translation may too.
_SOURCE_REPEAT = re.compile(r"\b(\w+)(?:[\W_]+\1\b){2,}", re.IGNORECASE | re.UNICODE)
# Laughter is written as repeated syllables whatever the source does ("Bwahahaha!").
_LAUGHTER = re.compile(r"h[aáàeéèêiíìoôốơớu]|kh[àì]|khúc", re.IGNORECASE)


LEAKED_NOTE = "leaked_note"
LOST_TEXT = "lost_text"
LENGTH_MIN, LENGTH_MAX = 0.55, 2.6


# Japanese sources (ADR-0018). Lengths compare characters (Japanese has no words): Vietnamese
# runs ~3.2 characters per kana/kanji, so these bounds sit as far around it as the English ones
# sit around ~1.0. A line half or more in kana/kanji was not translated.
JA_LENGTH_MIN, JA_LENGTH_MAX = 1.3, 7.5
JA_LENGTH_MIN_CHARS = 15


@dataclass(frozen=True, slots=True)
class Issue:
    segment_id: int | None
    severity: str  # error | warning | dev
    code: str
    message: str


def check_segment(
    seg: repo.SegmentRow,
    tr: repo.TranslationRow | None,
    utterances: list[repo.UtteranceRow],
    bible: Bible,
    volume_ordinal: int,
    chapter_ordinal: dict[int, int],
    allowed_words: set[str],
    glossary: ActiveGlossary | None = None,
    lang: str = "en",
    failure: str | None = None,
) -> list[Issue]:
    """``failure``: why the last try at a line without translation failed, if it was tried."""
    sid = seg.id
    if tr is None:
        source = "tiếng Nhật" if lang == "ja" else "tiếng Anh"
        if not failure:
            return [
                Issue(sid, "error", "untranslated", f"Chưa có bản dịch (sẽ giữ {source} khi xuất).")
            ]
        why = " ".join(re.sub(r"^\[\d+\] ", "", failure).split())[:200]
        return [
            Issue(
                sid,
                "error",
                "untranslated",
                f"Chưa có bản dịch (sẽ giữ {source} khi xuất). Lần thử cuối: {why}",
            )
        ]
    issues: list[Issue] = []
    problem = check_line(seg.source_text, tr.text)
    if problem:
        issues.append(Issue(sid, "error", "placeholder", f"Thẻ định dạng sai: {problem}"))
    if leaked := leaked_codes(tr.text, seg.source_text):
        # Also on a locked line: approving it by hand locked the code in with the wording.
        issues.append(
            Issue(
                sid,
                "warning",
                LEAKED_NOTE,
                f"Mã ghi chú lọt vào bản dịch (bị bỏ khi xuất): {leaked[0][:40]}",
            )
        )
    if tr.origin == "override":
        issues.append(
            Issue(sid, "dev", "override", "Tự khóa theo bản sửa tay cùng câu ở tập/đoạn khác.")
        )
    if tr.flag in repo.OLD_TEXT_FLAGS:
        issues.append(
            Issue(
                sid,
                "warning",
                "stale",
                "Chưa dịch lại xong; đang giữ bản dịch cũ (trước khi sửa sổ tay).",
            )
        )
    if tr.flag == "fallback":
        issues.append(
            Issue(
                sid,
                "warning",
                "fallback",
                "Dịch bằng model dự phòng (model chính từ chối hoặc hết hạn mức).",
            )
        )
    if tr.human_locked:
        return issues  # the user's own wording is not second-guessed beyond format
    if bible.translator_notes and (tn_text := translator_note_of(tr.notes)) is not None:
        words = len(tn_text.split())
        if words > TRANSLATOR_NOTE_MAX_WORDS:
            issues.append(
                Issue(
                    sid,
                    "warning",
                    TN_LONG,
                    f"Chú thích của người dịch dài {words} từ "
                    f"(nên tối đa {TRANSLATOR_NOTE_MAX_WORDS} từ)",
                )
            )
    vi = plain(tr.text)
    en = seg.plain_text
    kept = keep_phrases(bible)
    vi_rest, en_rest = (without_kept(vi, kept), without_kept(en, kept)) if kept else (vi, en)
    if lang == "ja":
        issues += _japanese_left(sid, vi, vi_rest, en)
    else:
        left = english_leftovers(vi_rest, allowed_words)
        if is_echo(en_rest, vi_rest, allowed_words):
            # Replaces the "english" warning: the whole line is untranslated, not a few words.
            issues.append(
                Issue(sid, "error", "echo", "AI chưa dịch thật: bản dịch gần như là bản gốc.")
            )
        elif len(left) >= 2:
            issues.append(
                Issue(sid, "warning", "english", f"Còn sót tiếng Anh: {', '.join(left[:5])}")
            )
        if len(en) >= 40 and vi:
            ratio = len(vi) / len(en)
            if not LENGTH_MIN <= ratio <= LENGTH_MAX:
                issues.append(
                    Issue(sid, "warning", "length", f"Tỷ lệ độ dài VI/EN = {ratio:.2f} bất thường")
                )
    m = next((r for r in _REPEAT.finditer(vi) if not _LAUGHTER.fullmatch(r.group(1))), None)
    if m is not None and not _SOURCE_REPEAT.search(en):
        issues.append(Issue(sid, "warning", "repeat", f"Lặp chữ: “{m.group(0)[:40]}”"))
    if en.count("“") == en.count("”") and vi.count("“") != vi.count("”"):
        issues.append(
            Issue(
                sid,
                "warning",
                "quotes",
                f"Dấu ngoặc kép lệch cặp: {vi.count('“')} mở, {vi.count('”')} đóng",
            )
        )
    speech = [u for u in utterances if u.kind == "speech"]
    vi_quotes = spoken(vi)
    if speech and len(vi_quotes) != len(speech):
        issues.append(
            Issue(
                sid,
                "warning",
                "utterances",
                f"Số lời thoại lệch: nguồn {len(speech)}, bản dịch {len(vi_quotes)}",
            )
        )
    if (lost := lost_text(seg.source_text, tr.text, lang=lang)) is not None:
        issues.append(Issue(sid, "error", LOST_TEXT, f"Bản dịch thiếu nội dung: {lost}"))
    at = (volume_ordinal, chapter_ordinal.get(seg.chapter_id, 1), seg.ordinal)
    notes = parse_notes(tr.notes) if len(vi_quotes) == len(speech) else []
    for note in [*notes, *_unnoted(notes, len(speech), en)]:
        if (pair := who_to_whom(bible, note.speaker, note.addressee)) is None:
            continue
        sp, dst = pair
        edge = bible.effective_edge(sp.id, dst, at)
        if edge is None or not 1 <= note.utterance <= len(vi_quotes):
            continue
        said = vi_quotes[note.utterance - 1]
        original = speech[note.utterance - 1].text if lang == "en" else None
        also = called_words(bible, sp.id, dst, at, original or "")
        bad, exception, swapped = address_check(said, edge, original, also, note.deviation)
        if swapped:
            issues.append(
                Issue(
                    sid,
                    "warning",
                    "role_swap",
                    f"{sp.code}→{note.addressee}: có thể đảo vai người nói và người nghe "
                    f"({edge.self_term}/{edge.other_term})",
                )
            )
        if exception:
            issues.append(
                Issue(
                    sid,
                    "dev",
                    "deviation",
                    f"{note.segment}#{note.utterance} {note.speaker}>{note.addressee} "
                    f"cố ý dùng {note.deviation}",
                )
            )
            continue
        if bad:
            issues.append(
                Issue(
                    sid,
                    "warning",
                    "pronoun",
                    f"{sp.code}→{note.addressee}: dùng “{', '.join(dict.fromkeys(bad))}” "
                    f"nhưng bảng xưng hô là {edge.self_term}/{edge.other_term}",
                )
            )
    vi_key = spelling_key(vi)
    for source, target in (glossary or active_glossary(bible)).hits(en):
        if spelling_key(target) not in vi_key:
            issues.append(
                Issue(sid, "warning", "glossary", f"Thiếu thuật ngữ đã chốt: {source} → {target}")
            )
    return issues


# Only unambiguous active clauses with explicit subject and object in both languages.
# Word order alone also reverses for passive voice, fronted objects and reported speech.
_ACTIVE = re.compile(
    r"(?:i(?: will|['’]ll)? (?:call|help|meet|see|love|miss|thank) you|"
    r"you(?: will|['’]ll)? (?:call|help|meet|see|love|miss|thank) me)"
)
_TRANSITIVE = re.compile(r"(\w+) (?:sẽ |đã )?(?:gọi(?: cho)?|giúp|gặp|thấy|yêu|nhớ|cảm ơn) (\w+)")


def address_check(
    said: str, edge: Edge, original: str | None, also: dict[int, set[str]], deviation: str | None
) -> tuple[list[str], bool, bool]:
    """Forbidden forms, justified exception and suspected reversal, shared with the benchmark."""
    mine, theirs = edge.self_term.lower(), edge.other_term.lower()
    bad = forbidden_pronouns(said, mine, theirs, original, also)
    if bad and deviation:
        meant = mine + " " + re.sub(r"[/,]", " ", deviation)
        if not forbidden_pronouns(said, meant, theirs, original, also):
            return [], True, False
    if original and not also and mine != theirs and not bad:
        trim = ' “”.!?,‘’"'
        source = original.strip(trim).lower()
        clause = _TRANSITIVE.fullmatch(said.strip(trim).lower())
        if clause and _ACTIVE.fullmatch(source):
            reversed_roles = (theirs, mine) if source.startswith("i") else (mine, theirs)
            return [], False, clause.groups() == reversed_roles
    return bad, False, False


def unambiguous_notes(raw: str) -> list[Note]:
    """One vote per quote, none if the translator gave conflicting attributions."""
    notes = list(dict.fromkeys(parse_notes(raw)))
    counts = Counter(n.utterance for n in notes)
    return [n for n in notes if counts[n.utterance] == 1]


def spoken(vi: str) -> list[str]:
    """The quotes of a translated line that hold words, in the order the notes count them."""
    return [q for q in QUOTES.findall(vi) if any(c.isalpha() for c in q)]


def who_to_whom(bible: Bible, speaker: str, addressee: str) -> tuple[Character, str] | None:
    """The two sides of a note as the address table names them (``GROUP`` for a whole group);
    None when the notebook does not know one of them."""
    sp, to = bible.character(speaker), bible.character(addressee)
    if sp is None or (to is None and addressee != GROUP):
        return None
    return sp, to.id if to else GROUP


_CALLS = r"(?:[Hh]ey|[Oo]h|[Hh]i|[Hh]ello|[Tt]hanks|[Tt]hank you|[Ss]orry|[Ww]ait)"


def called_words(
    bible: Bible, speaker: str, addressee: str, at: tuple[int, int, int], source: str
) -> dict[int, set[str]]:
    """The speaker's words with anyone else they call by name, by the sentence that does ("Oh,
    hey, Ren-kun"): one utterance has one addressee in the notes, but people turn to another
    halfway. A name in a list, beside a noun ("my sister, Chika, …") or as an answer is no call."""
    words: dict[int, set[str]] = {}
    for c in bible.characters:
        if c.id in {speaker, addressee}:
            continue
        names = [n for n in c.names() if n[:1].isupper() and n in source]
        if not names:
            continue
        name = rf"(?:{'|'.join(re.escape(n) for n in names)})(?:-\w+)?"
        call = re.compile(
            rf"\s*(?:(?:{_CALLS},?\s+)+{name}\s*(?:[,.!?…—]|$)|{name}\s*(?:!|,\s+(?:you|are|do|can)\b))"
        )
        calls = [k for k, (_, text) in enumerate(sentences(source)) if call.match(text)]
        if calls and (edge := bible.effective_edge(speaker, c.id, at)) is not None:
            for k in calls:
                words.setdefault(k, set()).update(
                    f"{edge.self_term} {edge.other_term}".lower().split()
                )
    return words


def _unnoted(notes: list[Note], speech: int, source: str) -> list[Note]:
    """Speech of a line the model wrote no speaker for, given the line's nearest one: a paragraph
    has one speaker ("“Listen,” she said. “I…”"), unless its narration names a second one."""
    have = {n.utterance for n in notes}
    if not have or speech_tags(QUOTES.sub(" ", source)) > 1:
        return []
    return [
        dataclasses.replace(
            min(notes, key=lambda n: abs(n.utterance - k)), utterance=k, deviation=None
        )
        for k in range(1, speech + 1)
        if k not in have
    ]


def _japanese_left(sid: int, vi: str, vi_rest: str, ja: str) -> list[Issue]:
    """The Japanese counterparts of the echo, "english" and length checks (ADR-0018)."""
    issues: list[Issue] = []
    left = japanese_leftovers(vi_rest)
    ja = strip_ruby(ja)  # furigana is shown to the model, not translated twice
    if is_japanese_echo(vi_rest):
        issues.append(
            Issue(sid, "error", "echo", "AI chưa dịch thật: bản dịch gần như là bản gốc.")
        )
    elif left:
        issues.append(Issue(sid, "warning", "japanese", f"Còn sót chữ Nhật: {', '.join(left[:5])}"))
    if len(ja) >= JA_LENGTH_MIN_CHARS and vi:
        ratio = len(vi) / len(ja)
        if not JA_LENGTH_MIN <= ratio <= JA_LENGTH_MAX:
            issues.append(
                Issue(
                    sid,
                    "warning",
                    "length",
                    f"Tỷ lệ độ dài VI/JA = {ratio:.2f} ký tự bất thường",
                )
            )
    return issues


@dataclass(frozen=True)
class ActiveGlossary:
    """The confirmed glossary entries with a target, in notebook order, and one matcher for all
    their sources: a line is scanned once instead of once per term."""

    pairs: tuple[tuple[str, str], ...]  # (source, target)
    matcher: TermMatcher
    by_source: dict[str, tuple[int, ...]]  # lower-cased name -> indexes into pairs

    def indexes(self, en: str) -> list[int]:
        """Indexes of the entries whose source occurs in ``en``, in notebook order."""
        return sorted({i for s in self.matcher.found(en) for i in self.by_source.get(s, ())})

    def hits(self, en: str) -> list[tuple[str, str]]:
        return [self.pairs[i] for i in self.indexes(en)]


def active_glossary(bible: Bible) -> ActiveGlossary:
    return _active_glossary(
        tuple(
            (g.target, tuple(g.names()))
            for g in bible.glossary
            if g.status != "proposed" and g.target and g.names()
        )
    )


@functools.lru_cache(maxsize=16)
def _active_glossary(terms: tuple[tuple[str, tuple[str, ...]], ...]) -> ActiveGlossary:
    by_source: dict[str, list[int]] = {}
    for i, (_target, names) in enumerate(terms):
        for name in names:
            by_source.setdefault(name.lower(), []).append(i)
    return ActiveGlossary(
        tuple((names[0], target) for target, names in terms),
        TermMatcher(name for _, names in terms for name in names),
        {k: tuple(v) for k, v in by_source.items()},
    )


@functools.lru_cache(maxsize=8192)
def term_pattern(source: str) -> re.Pattern[str]:
    """A glossary source as a whole-word, case-blind pattern, compiled once per term.

    QA checks every segment against every confirmed term (twice per refined line); an imported
    term set holds thousands of terms, past `re`'s own cache, so building the pattern inline
    recompiled it for each pair and a volume's QA took minutes.
    """
    return re.compile(rf"(?<!\w){re.escape(source)}(?!\w)", re.IGNORECASE)


# Warnings an editorial rewrite must not add: a refine that loses a quote mark, drops or merges
# an utterance, slips into the wrong pronoun, drops a confirmed glossary term, or leaves English
# is worse than the draft it replaces (in one blind review a chapter fell to 4.5/10 when the
# refine model rewrote "tôi" as "tớ").
REGRESSION_CODES = frozenset(
    {
        "placeholder",
        "quotes",
        "utterances",
        LOST_TEXT,
        "pronoun",
        "english",
        "japanese",
        "echo",
        "repeat",
        "glossary",
    }
)
_ITEMWISE_REGRESSION_CODES = ("pronoun", "glossary")


def regressions(
    seg: repo.SegmentRow,
    draft: repo.TranslationRow,
    candidate_text: str,
    candidate_notes: str,
    utterances: list[repo.UtteranceRow],
    bible: Bible,
    volume_ordinal: int,
    chapter_ordinal: dict[int, int],
    allowed: set[str],
    *,
    lang: str = "en",
) -> list[str]:
    """QA messages the candidate has beyond the draft's, for the codes in REGRESSION_CODES."""

    def counts(tr: repo.TranslationRow) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for i in check_segment(
            seg, tr, utterances, bible, volume_ordinal, chapter_ordinal, allowed, lang=lang
        ):
            if i.code in REGRESSION_CODES:
                out.setdefault(i.code, []).append(i.message)
        return out

    before = counts(draft)
    after = counts(draft.model_copy(update={"text": candidate_text, "notes": candidate_notes}))
    worse = [
        msg for code, msgs in after.items() if len(msgs) > len(before.get(code, [])) for msg in msgs
    ]
    # Pronoun and glossary messages name the exact pair/term, so compare them one by one: fixing
    # one utterance/term while breaking another keeps the count equal but is still a new slip
    # (benchmark ch.3 #132). Other codes quote text that any edit changes, so they stay count-based.
    for code in _ITEMWISE_REGRESSION_CODES:
        fresh = Counter(after.get(code, []))
        fresh.subtract(Counter(before.get(code, [])))
        worse += [m for m, n in fresh.items() if n > 0 and m not in worse]
    return worse


# Translator's notes (ADR-0019): checked only while the series has them on, because the export
# leaves them out otherwise. Not switchable: they only show up for readers who asked for notes.
TN_LONG = "translator_note_long"
