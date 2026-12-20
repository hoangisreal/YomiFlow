"""Parse Phase 2 output lines and utterance notes; validate placeholders."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from yomiflow.segment.placeholder import (
    PlaceholderError,
    skeleton_from_text,
    unescape,
    validate,
)
from yomiflow.source_lang import strip_ruby

# An echoed "VI:"/"EN:" label from the refine input must never reach the book.
_LINE = re.compile(r"^\s*\[(\d+)\]\s?(?:(?:VI|EN)\s*:\s*)?(.*)$")
# Refine/review doubts the editor saw but could not fix reliably: `? [n] reason` (ref-v4/rev-v3).
# Tolerates list markers, bold and a full-width question mark (U+FF1F), so a doubt never leaks
# into an open line.
_FULLWIDTH_QMARK = chr(0xFF1F)
_UNRESOLVED = re.compile(
    r"^\s*(?:[-*•]\s*)?\**\s*[?" + _FULLWIDTH_QMARK + r"]\s*\**\s*\[(\d+)\]\**\s*:?\s*(.*?)\s*$"
)
_TAG = re.compile(r"<\s*(/?)\s*t(\d+)\s*(/?)\s*>")
_NOTE = re.compile(r"⟦\s*([^⟧]*?)\s*⟧")
_NOTE_BODY = re.compile(r"^(\d+)#(\d+)\s*\|\s*([^>|]+?)\s*>\s*([^|]+?)\s*(?:\|\s*p\s*=\s*(.+))?$")


@dataclass(frozen=True, slots=True)
class Note:
    segment: int
    utterance: int
    speaker: str
    addressee: str
    deviation: str | None = None

    def render(self) -> str:
        dev = f"|p={self.deviation}" if self.deviation else ""
        return f"⟦{self.segment}#{self.utterance}|{self.speaker}>{self.addressee}{dev}⟧"


@dataclass(slots=True)
class ParsedLine:
    text: str
    notes: list[Note] = field(default_factory=list)

    def notes_text(self) -> str:
        return " ".join(n.render() for n in self.notes)


def parse_notes(raw: str) -> list[Note]:
    notes = []
    for body in _NOTE.findall(raw):
        m = _NOTE_BODY.match(body.strip())
        if m:
            notes.append(
                Note(int(m.group(1)), int(m.group(2)), m.group(3), m.group(4), m.group(5) or None)
            )
    return notes


def _open_tags(text: str) -> bool:
    """True while a paired placeholder opened in ``text`` is still unclosed."""
    depth = 0
    for m in _TAG.finditer(text):
        if m.group(3):
            continue
        depth += -1 if m.group(1) else 1
    return depth > 0


_REMARK = re.compile(r"^(\(.*\)|\[[^\]\d][^\]]*\]|[-*_=]{3,}|#.*|OK\.?|(EN|VI)\s*\d+\s*:.*|—.*—)$")
_OPEN_QUOTE = re.compile(r"^[“\"‘「『]")


def _continues(line: str, current: int, open_tag: bool, next_numbered: int | None) -> bool:
    """Whether an un-numbered line provably is the rest of line ``current``.

    Models sometimes break a paragraph before its second utterance (`[5] “A,” tôi nói.` /
    `“B?” ⟦5#1…⟧`); dropping that half lost text and notes from the book. But appending any
    stray line would put commentary or the text of a paragraph whose number the model dropped
    into the book (doubled once that paragraph is repaired), so a line must prove it belongs:
    an open placeholder, utterance notes that all name ``current``, or a quoted line sitting
    directly before ``[current+1]``.
    """
    if open_tag:
        return True
    if _REMARK.match(line):
        return False
    notes = parse_notes(line)
    if notes:
        return all(n.segment == current for n in notes)
    return next_numbered == current + 1 and _OPEN_QUOTE.match(line) is not None


def parse_output(text: str) -> dict[int, ParsedLine]:
    """``[n] text ⟦notes⟧`` lines → {n: ParsedLine}; commentary never reaches the book."""
    out: dict[int, ParsedLine] = {}
    current: int | None = None
    lines = [raw.strip().strip("`") for raw in text.splitlines()]
    lines = [ln for ln in lines if ln]
    ids = [int(m.group(1)) if (m := _LINE.match(ln)) else None for ln in lines]
    for i, line in enumerate(lines):
        if _UNRESOLVED.match(line):  # a reviewer's doubt, never book text (parse_unresolved)
            current = None
            continue
        m = _LINE.match(line)
        if m:
            current = int(m.group(1))
            body = m.group(2)
            if current in out:  # a duplicate id: keep the first, the model repeated itself
                current = None
                continue
            out[current] = ParsedLine("")
        elif current is None or not _continues(
            line,
            current,
            _open_tags(out[current].text),
            next((n for n in ids[i + 1 :] if n is not None), None),
        ):
            current = None
            continue
        else:
            body = line
        notes = parse_notes(body)
        clean = _NOTE.sub("", body).strip()
        pl = out[current]
        pl.text = f"{pl.text} {clean}".strip() if pl.text else clean
        pl.notes.extend(notes)
    return out


def parse_unresolved(text: str) -> dict[int, str]:
    """``? [n] reason`` lines → {n: reason}; the first reason wins, empty reasons are dropped."""
    out: dict[int, str] = {}
    for raw in text.splitlines():
        m = _UNRESOLVED.match(raw.strip().strip("`"))
        if m and m.group(2):
            out.setdefault(int(m.group(1)), m.group(2))
    return out


# Benchmark v0 measured Vietnamese/English plain length ≈ 1.0. Far below that on a real
# paragraph means the model broke the line and the rest was dropped; much longer while the next
# line is missing means the next paragraph was merged in. A ratio cut-off (2.2) misses the
# common case of two paragraphs of similar length (≈ 2.0), so the excess is compared with the
# missing paragraph instead.
MIN_LENGTH_RATIO = 0.45
MIN_CHECKED_CHARS = 80
MIN_MERGED_EXCESS = 40
SHORT = "quá ngắn so với nguồn, có thể thiếu ý"
MERGED = "dài bất thường và đoạn kế bị thiếu, có thể đã gộp đoạn kế vào đây"


# A Japanese source is denser: Vietnamese runs ~3.2 characters per source character (ADR-0018).
# Source lengths are scaled by this before the comparisons above, which were measured on English.
JA_LENGTH_SCALE = 3.2


def _plain_len(text: str) -> int:
    return len(" ".join(unescape(_TAG.sub("", text)).split()))


def _source_len(text: str, lang: str) -> float:
    if lang == "ja":
        # Furigana readings (｜base《reading》) are shown to the model, not translated.
        return _plain_len(strip_ruby(text)) * JA_LENGTH_SCALE
    return _plain_len(text)


def length_problem(
    source_text: str, translated: str, *, missing_next: str | None = None, lang: str = "en"
) -> str | None:
    """SHORT or MERGED when the length of a valid line looks like lost or swallowed text.

    ``missing_next`` is the source of the directly following segment when the reply lacks it.
    """
    src, out = _source_len(source_text, lang), _plain_len(translated)
    if not src:
        return None
    if missing_next is not None:
        excess = out - src
        if excess >= max(MIN_MERGED_EXCESS, _source_len(missing_next, lang) / 2):
            return MERGED
    if src >= MIN_CHECKED_CHARS and out < MIN_LENGTH_RATIO * src:
        return SHORT
    return None


def normalize_quotes(source_text: str, translated: str) -> str:
    """Convert balanced ASCII straight quotes ``"..."`` to curly ``“...”`` when source uses them.

    Models occasionally slip from ``“...”`` to ``"..."`` mid-chapter. Placeholder tags carry no
    attributes (only ``<tN>``/``</tN>``/``<tN/>``), so pairing straight quotes across the text
    cannot break markup; unbalanced counts are left untouched for QA to flag.
    """
    if '"' not in translated or ("“" not in source_text and "”" not in source_text):
        return translated
    if translated.count('"') % 2 != 0:
        return translated
    out: list[str] = []
    opening = True
    for ch in translated:
        if ch == '"':
            out.append("“" if opening else "”")
            opening = not opening
        else:
            out.append(ch)
    return "".join(out)


# Two letters, then tags with no space, then a letter: "<t1>“Anh</t1><t2>tự hào" read
# "“Anhtự hào" in the book. Vietnamese words never run across tags except a one-letter drop
# cap ("<t1>T</t1><t2>ôi"), which the two-letter lookbehind leaves alone.
_GLUED = re.compile(r"(?<=[^\W\d_]{2})((?:</t\d+>)*)((?:<t\d+>)*)(?=[^\W\d_])")


def unglue_tags(translated: str) -> str:
    def fix(m: re.Match[str]) -> str:
        closing, opening = m.group(1), m.group(2)
        if not closing and not opening:
            return m.group(0)
        return f"{closing} {opening}"

    return _GLUED.sub(fix, translated)


# Punctuation glued directly to the next word/quote (inherited from some EN EPUBs, e.g.
# "Part 1:The Start" -> "Phần 1:Khởi đầu" or "hand.“Dark" -> "tay tôi.“Thiếu"). URLs ("https://",
# "mailto:a@b"), times ("10:30") and stylized titles ("Re:Kindle") are left untouched.
_COLON_GLUED = re.compile(r"(\w+):((?:</t\d+>)*)((?:<t\d+>)*)([^\W\d_]\w*)")
_COLON_KEEP_PREFIX = frozenset({"mailto", "about", "urn", "tel", "data", "http", "https", "re"})
_QUOTE_GLUED = re.compile(r"(?<=[.!?])((?:</t\d+>)*)((?:<t\d+>)*)(?=“)")


def unglue_punctuation(translated: str, *, source_text: str = "") -> str:
    src_plain = " ".join(unescape(_TAG.sub("", source_text)).split()).casefold()

    def fix_colon(m: re.Match[str]) -> str:
        prefix, closing, opening, suffix = m.group(1), m.group(2), m.group(3), m.group(4)
        if prefix.casefold() in _COLON_KEEP_PREFIX:
            return m.group(0)
        if src_plain and f"{prefix}:{suffix}".casefold() in src_plain:
            return m.group(0)
        return f"{prefix}:{closing} {opening}{suffix}"

    out = _COLON_GLUED.sub(fix_colon, translated)
    return _QUOTE_GLUED.sub(lambda m: f"{m.group(1)} {m.group(2)}", out)


def polish(source_text: str, translated: str) -> str:
    """Deterministic typography fixes applied before text reaches the book: curly quotes when
    the source uses them, and spaces where words or punctuation were glued."""
    return unglue_punctuation(
        unglue_tags(normalize_quotes(source_text, translated)), source_text=source_text
    )


# Refine guards against an editor echoing a status token ("[5] OK") or dropping half a sentence.
_REFINE_SENTINEL = frozenset(
    {
        "ok",
        "no change",
        "no changes",
        "unchanged",
        "looks good",
        "n/a",
        "null",
        "none",
        "không cần sửa",
        "giữ nguyên",
        "ổn",
    }
)
REFINE_MIN_DRAFT_CHARS = 40
REFINE_MIN_DRAFT_RATIO = 0.55
REFINE_MIN_SOURCE_RATIO = 0.75


def refine_problem(
    old_text: str, new_text: str, *, source_text: str | None = None, lang: str = "en"
) -> str | None:
    """Refuse refine replies that look like meta-commentary or severe deletion collapse."""
    old_plain = " ".join(unescape(_TAG.sub("", old_text)).split())
    new_plain = " ".join(unescape(_TAG.sub("", new_text)).split())
    if len(old_plain) >= 12 and new_plain.casefold().rstrip(".!") in _REFINE_SENTINEL:
        return "trả về câu meta thay vì bản dịch"
    # Allow shrinking a bloated/repetitive draft back down to normal source length.
    if (
        len(old_plain) >= REFINE_MIN_DRAFT_CHARS
        and len(new_plain) < REFINE_MIN_DRAFT_RATIO * len(old_plain)
        and (
            source_text is None
            or len(new_plain) < REFINE_MIN_SOURCE_RATIO * _source_len(source_text, lang)
        )
    ):
        return "bản sửa bị cắt cụt so với bản nháp"
    return None


def check_line(source_text: str, translated: str) -> str | None:
    """Problem description for a translated line, or None when it can be applied."""
    if not translated.strip():
        return "trống"
    try:
        validate(skeleton_from_text(source_text), translated)
    except PlaceholderError as exc:
        return "; ".join(exc.problems)
    return None
