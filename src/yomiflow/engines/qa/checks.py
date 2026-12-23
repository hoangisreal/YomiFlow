"""Automatic QA: leftovers, length, repetition, placeholders, utterances, pronouns, glossary.

QA only reports into the inbox (``qa_issue``); it never edits a translation. The pronoun check is
negative: it flags pronouns the effective edge forbids and ignores dropped pronouns and
third-person forms ("anh ấy", "cô ta", "hắn").
"""

from __future__ import annotations

import functools
import hashlib
import re
import sqlite3
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from difflib import SequenceMatcher

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.bible.model import GROUP, Bible, Edge, edge_key
from yomiflow.content.segment.structure import SPEECH_QUOTES
from yomiflow.engines.lines import (
    TRANSLATOR_NOTE_MAX_WORDS,
    check_line,
    leaked_codes,
    parse_notes,
    translator_note_of,
)
from yomiflow.infra.store import repo
from yomiflow.shared.source_lang import JA_RUN, JA_SCRIPT, strip_ruby

_TAGS = re.compile(r"<\s*/?\s*t\d+\s*/?\s*>")
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?", re.UNICODE)
# The segmenter's own pattern (incl. British ‘…’): a translation that keeps the source's quote
# style must count as many lines as the segmenter found, or the pronoun checks are skipped.
_QUOTES = SPEECH_QUOTES
_REPEAT = re.compile(r"\b(\w+)(?:\s+\1\b){3,}", re.IGNORECASE | re.UNICODE)
# "Oh no no no no", "No, no, no!": the source repeats a word itself, so the translation may too.
_SOURCE_REPEAT = re.compile(r"\b(\w+)(?:[\W_]+\1\b){2,}", re.IGNORECASE | re.UNICODE)
# Laughter is written as repeated syllables whatever the source does ("Bwahahaha!").
_LAUGHTER = re.compile(r"h[aáàeéèêiíìoôốơớu]|kh[àì]|khúc", re.IGNORECASE)

EN_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "you",
        "your",
        "is",
        "are",
        "was",
        "were",
        "what",
        "this",
        "that",
        "with",
        "have",
        "has",
        "for",
        "not",
        "but",
        "my",
        "me",
        "i'm",
        "it's",
        "don't",
        "can't",
        "of",
        "to",
        "in",
        "on",
        "he",
        "she",
        "they",
        "them",
        "their",
        "there",
        "here",
        "would",
        "could",
        "should",
    }
)
# Stopwords that are also everyday Vietnamese words: "nói to", "bản in", "quả me". On their own
# they are no evidence of English; they count only beside an unambiguous English stopword, since
# "english" is a refine regression code and a false hit refuses a good edit.
EN_VI_AMBIGUOUS = frozenset({"to", "in", "me", "on"})
# Personal pronouns checked against the effective edge.
CHECKED_PRONOUNS = frozenset(
    {"tôi", "tao", "tớ", "ta", "mày", "ngươi", "cậu", "bạn", "tui", "mình"}
)
# Kinship pronouns also checked when forbidden by the edge, with stricter noun/3rd-person guards
# so phrases like "anh ấy", "anh trai", "anh hùng", "tiếng Anh", "Anh Tanaka" do not false-positive.
CHECKED_KINSHIP = frozenset({"anh", "em", "chị", "cô", "ông", "bà"})
THIRD_PERSON_NEXT = frozenset({"ấy", "ta", "kia", "nọ", "đó", "nhóc", "bé", "chủ"})
PLURAL_PREV = frozenset(
    {"chúng", "các", "những", "bọn", "cô", "anh", "ông", "bà", "chị", "hắn", "người", "cậu", "hai"}
)
KINSHIP_PREV = PLURAL_PREV | frozenset(
    {
        "đàn",
        "thằng",
        "con",
        "chú",
        "lão",
        "tiểu",
        "đại",
        "nhị",
        "tam",
        "một",
        "ba",
        "mấy",
        "lũ",
        "tụi",
        "trẻ",
        "làm",
        "thầy",  # "thầy cô" = teachers
        "cái",  # "cái chị đại học đó" = that woman: someone else, not the listener
    }
)
KINSHIP_NEXT = THIRD_PERSON_NEXT | frozenset(
    {
        "này",
        "trai",
        "gái",
        "ruột",
        "họ",
        "rể",
        "dâu",
        "chồng",
        "vợ",
        "cả",
        "út",
        "hai",
        "ba",
        "tư",
        "nhỏ",
        "chàng",
        "nàng",
        "em",
        "chị",
        "của",
        "nhà",
        "mình",
        "tôi",
        "tớ",
        "cậu",
        "nó",
        "hắn",
        "bạn",
        "anh",
        "cô",
        "ông",
        "bà",
        "chú",
        # "cô đơn", "cô giáo", "ông nội", "bà ngoại", "ông trời", "bà già"…: words, not "you".
        "đơn",
        "độc",
        "lập",
        "đọng",
        "đặc",
        "giáo",
        "nội",
        "ngoại",
        "trời",
        "già",
        "cụ",
        "tiên",
        "hoàng",
        "chủ",
        "y",  # "cô y tá"
        "con",  # "bà con" = neighbours/folks
        "lão",  # "ông lão", "bà lão": an old man or woman
    }
)
# Kinship word + a job is someone else too. Two words, since the first alone also starts verbs
# and adverbs said to the listener ("ông bác bỏ…", "cô nhân tiện…").
JOB_NEXT = frozenset(
    {
        ("bác", "sĩ"),
        ("bảo", "vệ"),
        ("cảnh", "sát"),
        ("giám", "đốc"),
        ("hàng", "xóm"),
        ("hiệu", "trưởng"),
        ("luật", "sư"),
        ("nhân", "viên"),
        ("quản", "gia"),
        ("quản", "lý"),
        ("thư", "ký"),
        ("tài", "xế"),
    }
)
# "tự mình", "một mình", "tụi mình", "nghĩ mình", "giữ mình", "nhà mình", "lòng mình":
# reflexive, plural or possessive uses, not the speaker naming themself as "mình".
MINH_PREV = frozenset(
    {
        "tự",
        "một",
        "của",
        "chính",
        "bản",
        "chúng",
        "bọn",
        "tụi",
        "hai",
        "đứa",
        "thân",
        "riêng",
        "lấy",
        "lòng",
        "nhà",
        "giữ",
        "cho",
        "nghĩ",
        "quên",
        "liều",
        "về",
        # "đặt mình vào…" = put oneself in…
        "đặt",
        # "lớp mình", "trường mình", "gia đình mình": "our" after a group the listener shares,
        # natural even for a speaker who says "tôi" (agy v2 run). "ý mình", "tim mình" stay
        # flagged: that "mình" is the speaker alone.
        "lớp",
        "trường",
        "đội",
        "nhóm",
        "khối",
        "đình",
        "xóm",
        "quê",
        "clb",
        "bộ",
    }
)
ANH_COMPOUND_PREV = frozenset(
    {"tinh", "tuấn", "tiếng", "nước", "người", "môn", "chữ", "bản", "xứ", "vương"}
)
ANH_COMPOUND_NEXT = frozenset(
    {"hùng", "dũng", "tuấn", "tài", "minh", "hào", "kiệt", "linh", "quốc", "ngữ", "văn"}
)
# "là bạn", "làm bạn", "kết bạn", "không có bạn", "bạn của anh", "tình bạn": noun, not "you".
FRIEND_PREV = frozenset(
    {
        "là",
        "làm",
        "kết",
        "các",
        "những",
        "người",
        "bạn",
        "khối",
        "nhiều",
        "có",
        "không",
        "ông",
        "anh",
        "cô",
        "mấy",
        "ít",
        "chẳng",
        "một",
        "tình",
        "đứa",
        "vài",
        # "đám bạn", "cậu bạn" (that boy), "tìm bạn": a friend (agy v2 run)
        "đám",
        "cậu",
        "tụi",
        "bọn",
        "lũ",
        "nhóm",
        "tìm",
        "kiếm",
    }
)
FRIEND_NEXT = frozenset(
    {
        "bè",
        "thân",
        "học",
        "cùng",
        "gái",
        "trai",
        "đồng",
        "khác",
        "của",
        "cũ",
        "mình",
        "tôi",
        "anh",
        "em",
        "cậu",
        "tớ",
        "nữ",
        "nam",
        "thuở",  # "bạn thuở nhỏ" = childhood friend
        "chung",  # "bạn chung lớp"
    }
)

LEAKED_NOTE = "leaked_note"
LENGTH_MIN, LENGTH_MAX = 0.55, 2.6
# A translation this similar to its source was not really translated (the model echoed it).
# Similarity, not a stopword count: stopwords are only ~40-50% of an English line.
ECHO_RATIO, ECHO_MIN_CHARS = 0.8, 20
# A letter only Vietnamese uses: its presence means the line was (at least partly) translated.
# Letters only Vietnamese writes: é, à, ô… also appear in French or Spanish words ("café").
_VI_LETTER = re.compile("[ảạăằắẳẵặầấẩẫậẻẽẹềếểễệỉĩịỏọồốổỗộơờớởỡợủũụưừứửữựỳỷỹỵđ]", re.IGNORECASE)
_LATIN_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
_HONORIFIC = re.compile(r"-(?:san|chan|kun|sama|senpai|sensei|dono|nee|nii|tan)$", re.IGNORECASE)

# Japanese sources (ADR-0018). Lengths compare characters (Japanese has no words): Vietnamese
# runs ~3.2 characters per kana/kanji, so these bounds sit as far around it as the English ones
# sit around ~1.0. A line half or more in kana/kanji was not translated.
JA_LENGTH_MIN, JA_LENGTH_MAX = 1.3, 7.5
JA_LENGTH_MIN_CHARS = 15
JA_ECHO_SHARE = 0.5
# The model's furigana notation (``｜gốc《cách đọc》``) or JP brackets copied into the line.
_RUBY_MARK = re.compile(r"[｜《》「」『』]")


def japanese_leftovers(vi: str) -> list[str]:
    """Runs of kana/kanji (and furigana or Japanese bracket marks) left in a translation. Names
    do not count: a Vietnamese line writes them in Latin letters (phrases kept on purpose are
    removed first)."""
    runs = list(dict.fromkeys(JA_RUN.findall(vi)))
    marks = list(dict.fromkeys(_RUBY_MARK.findall(vi)))
    return runs + (["".join(marks)] if marks else [])


def is_japanese_echo(vi: str) -> bool:
    letters = sum(1 for c in vi if c.isalpha())
    return letters > 0 and len(JA_SCRIPT.findall(vi)) / letters >= JA_ECHO_SHARE


@dataclass(frozen=True, slots=True)
class Issue:
    segment_id: int | None
    severity: str  # error | warning | dev
    code: str
    message: str


def plain(text: str) -> str:
    return " ".join(_TAGS.sub("", text).split())


def is_echo(en: str, vi: str, allowed: Collection[str] = frozenset()) -> bool:
    """True when ``vi`` is (nearly) the English source returned unchanged.

    "The same as the source" is not enough: a line of names ("Amane-san?"), a romaji title, or one
    that already reads Vietnamese ("…-senpai đấy ạ?") is translated as far as it can be. It is an
    echo only if English words are left once names, honorifics and short romaji words are set aside.
    """
    if len(en) < ECHO_MIN_CHARS or not vi or _VI_LETTER.search(vi):
        return False
    match = SequenceMatcher(None, en.lower(), vi.lower(), autojunk=False)
    # Cheap upper bounds first: ratio() is quadratic and QA calls this for every line.
    if (
        match.real_quick_ratio() < ECHO_RATIO
        or match.quick_ratio() < ECHO_RATIO
        or match.ratio() < ECHO_RATIO
    ):
        return False
    return any(
        len(w) >= 3
        # A capitalised word is a name or romaji, unless it is plain English ("The", "Who").
        and (not w[0].isupper() or w.lower() in EN_STOPWORDS)
        and not _HONORIFIC.search(w)
        and w.lower() not in allowed
        for w in _LATIN_WORD.findall(vi)
    )


def english_leftovers(vi: str, allowed: set[str]) -> list[str]:
    words = [w for w in _WORD.findall(vi.lower()) if w not in allowed]
    hits = [w for w in words if w in EN_STOPWORDS]
    if all(w in EN_VI_AMBIGUOUS for w in hits):
        return []
    return hits


def _adjacent(text: str, a: re.Match[str], b: re.Match[str]) -> bool:
    """True when only whitespace separates two word tokens (no comma/period/quote between them)."""
    between = text[a.end() : b.start()]
    return not between or between.isspace()


def forbidden_pronouns(utterance: str, self_term: str, other_term: str) -> list[str]:
    allowed = set(self_term.lower().split()) | set(other_term.lower().split())
    tokens = list(_WORD.finditer(utterance))
    found: list[str] = []
    for i, m in enumerate(tokens):
        w = m.group(0).lower()
        if w in allowed or (w not in CHECKED_PRONOUNS and w not in CHECKED_KINSHIP):
            continue
        prev_raw = (
            tokens[i - 1].group(0) if i > 0 and _adjacent(utterance, tokens[i - 1], m) else ""
        )
        nxt_raw = (
            tokens[i + 1].group(0)
            if i + 1 < len(tokens) and _adjacent(utterance, m, tokens[i + 1])
            else ""
        )
        prev, nxt = prev_raw.lower(), nxt_raw.lower()
        if w in CHECKED_KINSHIP:
            if prev in KINSHIP_PREV or nxt in KINSHIP_NEXT:
                continue
            if w == "anh" and (prev in ANH_COMPOUND_PREV or nxt in ANH_COMPOUND_NEXT):
                continue
            if i + 2 < len(tokens) and (nxt, tokens[i + 2].group(0).lower()) in JOB_NEXT:
                continue
            if nxt_raw and nxt_raw[0].isupper():  # "Anh Tanaka", "Chị Yuki": 3rd-person title+name
                continue
            found.append(w)
            continue
        if nxt in THIRD_PERSON_NEXT and w != "ta":
            continue
        if w in {"ta", "tôi"} and prev in PLURAL_PREV:  # chúng ta, cô ta, chúng tôi…
            continue
        if w == "bạn" and (nxt in FRIEND_NEXT or prev in FRIEND_PREV):
            continue
        if w == "mình" and (prev in MINH_PREV or nxt == "mẩy"):
            continue
        # After the speaker already named themself by the table ("Tôi biết mình…"), "mình" is
        # reflexive. A real run flagged it, and the refine hint turned it into "Tôi biết tôi…".
        self_terms = set(self_term.lower().split())
        if w == "mình" and any(t.group(0).lower() in self_terms for t in tokens[:i]):
            continue
        found.append(w)
    return found


def _check_segment(
    seg: repo.SegmentRow,
    tr: repo.TranslationRow | None,
    utterances: list[repo.UtteranceRow],
    bible: Bible,
    volume_ordinal: int,
    chapter_ordinal: dict[int, int],
    allowed_words: set[str],
    glossary: ActiveGlossary | None = None,
    lang: str = "en",
) -> list[Issue]:
    sid = seg.id
    if tr is None:
        source = "tiếng Nhật" if lang == "ja" else "tiếng Anh"
        return [
            Issue(sid, "error", "untranslated", f"Chưa có bản dịch (sẽ giữ {source} khi xuất).")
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
    if tr.flag == "stale":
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
    vi_quotes = [q for q in _QUOTES.findall(vi) if any(c.isalpha() for c in q)]
    if speech and len(vi_quotes) != len(speech):
        issues.append(
            Issue(
                sid,
                "warning",
                "utterances",
                f"Số lời thoại lệch: nguồn {len(speech)}, bản dịch {len(vi_quotes)}",
            )
        )
    at = (volume_ordinal, chapter_ordinal.get(seg.chapter_id, 1), seg.ordinal)
    for note in parse_notes(tr.notes):
        if note.deviation:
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
        sp, to = bible.character(note.speaker), bible.character(note.addressee)
        if sp is None or (to is None and note.addressee != "*group"):
            continue
        edge = bible.effective_edge(sp.id, to.id if to else GROUP, at)
        if (
            edge is None
            or not 1 <= note.utterance <= len(vi_quotes)
            or len(vi_quotes) != len(speech)
        ):
            continue
        bad = forbidden_pronouns(vi_quotes[note.utterance - 1], edge.self_term, edge.other_term)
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
    vi_low = vi.lower()
    for source, target in (glossary or active_glossary(bible)).hits(en):
        if target.lower() not in vi_low:
            issues.append(
                Issue(sid, "warning", "glossary", f"Thiếu thuật ngữ đã chốt: {source} → {target}")
            )
    return issues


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
    by_source: dict[str, tuple[int, ...]]  # lower-cased source -> indexes into pairs

    def indexes(self, en: str) -> list[int]:
        """Indexes of the entries whose source occurs in ``en``, in notebook order."""
        return sorted(i for s in self.matcher.found(en) for i in self.by_source.get(s, ()))

    def hits(self, en: str) -> list[tuple[str, str]]:
        return [self.pairs[i] for i in self.indexes(en)]


def active_glossary(bible: Bible) -> ActiveGlossary:
    return _active_glossary(
        tuple((g.source, g.target) for g in bible.glossary if g.status != "proposed" and g.target)
    )


@functools.lru_cache(maxsize=16)
def _active_glossary(pairs: tuple[tuple[str, str], ...]) -> ActiveGlossary:
    by_source: dict[str, list[int]] = {}
    for i, (source, _target) in enumerate(pairs):
        by_source.setdefault(source.lower(), []).append(i)
    return ActiveGlossary(
        pairs,
        TermMatcher(source for source, _ in pairs),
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


def allowed_words(bible: Bible) -> set[str]:
    """Words that are not "leftover English": character names and glossary targets."""
    allowed: set[str] = set()
    for c in bible.characters:
        for n in c.names():
            allowed |= set(n.lower().split())
    for g in bible.glossary:
        if g.category != KEEP_CATEGORY:  # kept phrases count whole (keep_phrases), not per word
            allowed |= set(g.target.lower().split())
    return allowed


# Glossary entries the user marked "always keep as is" from the issue list: source == target.
# They are removed as whole phrases before the English checks, so keeping "Good Night Club" does
# not make every other "good" or "night" in the book look translated.
KEEP_CATEGORY = "keep"


def keep_phrases(bible: Bible) -> list[str]:
    phrases = {g.source.strip() for g in bible.glossary if g.category == KEEP_CATEGORY}
    return sorted((p for p in phrases if p), key=len, reverse=True)  # longest first


def without_kept(text: str, phrases: list[str]) -> str:
    for p in phrases:
        # Whole words only: keeping "Rei" must not eat the start of "Reiko".
        text = re.sub(rf"(?<!\w){re.escape(p)}(?!\w)", " ", text, flags=re.IGNORECASE)
    return " ".join(text.split())


# Warnings an editorial rewrite must not add: a refine that loses a quote mark, drops or merges
# an utterance, slips into the wrong pronoun, drops a confirmed glossary term, or leaves English
# is worse than the draft it replaces (in one blind review a chapter fell to 4.5/10 when the
# refine model rewrote "tôi" as "tớ").
REGRESSION_CODES = frozenset(
    {
        "placeholder",
        "quotes",
        "utterances",
        "pronoun",
        "english",
        "japanese",
        "echo",
        "repeat",
        "glossary",
    }
)
_ITEMWISE_REGRESSION_CODES = ("pronoun", "glossary")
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
        "quotes",
        "utterances",
        "repeat",
        "length",
        "glossary",
        "glossary_drift",
        "bible_suspect",
    }
)
GLOSSARY_DRIFT_MIN_SEGMENTS = 3
GLOSSARY_DRIFT_MIN_RATIO = 0.5
BIBLE_SUSPECT_MIN_WARNINGS = 4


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
        for i in _check_segment(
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


def _volume_issues(
    segs: list[repo.SegmentRow],
    translations: dict[int, repo.TranslationRow],
    bible: Bible,
    seg_issues: list[Issue],
) -> list[Issue]:
    """Cross-segment QA warnings: glossary adherence drift and frequently contradicted edges."""
    out: list[Issue] = []
    # Glossary adherence across translated, unlocked segments (Trucheman measureGlossaryAdherence).
    active = [
        (s.plain_text, plain(tr.text).lower())
        for s in segs
        if (tr := translations.get(s.id)) is not None and not tr.human_locked
    ]
    glossary = active_glossary(bible)
    totals = [0] * len(glossary.pairs)
    matches = [0] * len(glossary.pairs)
    for en, vi_low in active:
        for i in glossary.indexes(en):
            totals[i] += 1
            if glossary.pairs[i][1].lower() in vi_low:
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
        if len(sids) >= BIBLE_SUSPECT_MIN_WARNINGS:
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
        quotes = [q for q in _QUOTES.findall(vi) if any(c.isalpha() for c in q)]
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


# The pronoun message of _check_segment, as quoted in a refused edit's attempt error.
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


# Translator's notes (ADR-0019): checked only while the series has them on, because the export
# leaves them out otherwise. Not switchable: they only show up for readers who asked for notes.
TN_LONG = "translator_note_long"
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


def run_qa(
    conn: sqlite3.Connection, volume_id: int, *, segment_ids: list[int] | None = None
) -> list[Issue]:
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
    issues: list[Issue] = []
    for s in segs:
        if not any(ch.isalpha() for ch in s.plain_text):
            continue
        issues += _check_segment(
            s,
            translations.get(s.id),
            utts.get(s.id, []),
            bible,
            volume.ordinal,
            chapters,
            allowed,
            glossary,
            volume.source_lang,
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
        issues += _volume_issues(segs, translations, bible, issues)
        issues += pronoun_flips(segs, translations, utts, bible, volume.ordinal, chapters)
        issues += [
            Issue(
                None,
                "warning",
                "bible_suspect",
                f"Cặp xưng hô {p.pair}: {p.reason()} — sổ tay có thể sai, xem cặp này ở trang "
                "Sổ tay",
            )
            for p in refine_pushback(conn, volume_id, bible).values()
        ]
    # Last, so checks that read earlier findings (_volume_issues) still see them.
    off = repo.qa_rules_off(conn, volume.series_id) & SWITCHABLE_CODES
    issues = [i for i in issues if i.code not in off]
    repo.replace_qa_issues(
        conn,
        volume_id=volume_id,
        issues=[(i.segment_id, i.severity, i.code, i.message) for i in issues],
        segment_ids=segment_ids,
        checked={sid: t.text for sid, t in translations.items()},
    )
    return issues
