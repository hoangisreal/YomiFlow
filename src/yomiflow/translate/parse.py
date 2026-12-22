"""Parse Phase 2 output lines and utterance notes; validate placeholders."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from yomiflow.segment.placeholder import (
    XML_BAD,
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


# Translator's notes (ADR-0019): `⟦n#tn|text⟧` at the end of line n, beside the utterance notes.
# The ⟦…⟧ form means a note can never reach the book text, even with the option off: every ⟦…⟧
# is cut from a line, and _NOTE_BODY never reads "tn" as an utterance.
_TN = re.compile(r"⟦\s*(\d+)\s*#\s*tn\s*[|:]\s*([^⟧\n]*?)\s*⟧", re.IGNORECASE)
# Without its line id (`⟦tn|…⟧`): belongs to the line it sits on.
_TN_BARE = re.compile(r"⟦\s*tn\s*[|:]\s*([^⟧\n]*?)\s*⟧", re.IGNORECASE)
# A note the model never closed would otherwise stay in the text and print in the book.
_TN_UNCLOSED = re.compile(r"\s*⟦\s*(?:\d+\s*#\s*)?tn\s*[|:][^⟧]*$", re.IGNORECASE)
# A note the model wrapped over several lines: joined back onto its line before the reply is
# split, or its second half would read as a continuation of the line and print in the book.
# Never across a numbered line (`[n]`): an unclosed ⟦ must not swallow the lines after it.
_TN_WRAPPED = re.compile(r"⟦\s*(?:\d+\s*#\s*)?tn\s*[|:][^⟦⟧]*⟧", re.IGNORECASE)
_NUMBERED_LINE = re.compile(r"\n[\s`]*\[\d+\]")

# Exactly the codes this app writes, closed or not. Text stored by v0.1.3's AI review can hold
# them, and there "cut every ⟦…⟧" would be too much: a book may use the brackets itself.
# An unclosed code ends at a tag or a sentence mark too: what is glued to it is the book's.
_CODE = re.compile(
    r"\s*⟦\s*(?:(?:\d+\s*#\s*)?tn\s*[|:][^⟧]*(?:⟧|$)"
    r"|\d+\s*#\s*\d+\s*\|(?:[^⟦⟧]*⟧|[^\s⟦⟧“”\"<.,!?…]*))",
    re.IGNORECASE,
)


def _unwrap_note(m: re.Match[str]) -> str:
    span = m.group()
    if "\n" not in span or _NUMBERED_LINE.search(span):
        return span
    return " ".join(span.split())


# Far past the 40 words asked for: a runaway reply, not a note. Dropped, the line is kept.
TN_MAX_CHARS = 600


def clean_note_text(text: str) -> str:
    """One line, no ⟦ ⟧ (they delimit the stored note), no XML-forbidden control chars."""
    stripped = XML_BAD.sub("", text).replace("⟦", "").replace("⟧", "")
    return " ".join(stripped.split())


@dataclass(frozen=True, slots=True)
class TranslatorNote:
    segment: int  # the line's ordinal in its chapter, as in `[n]`
    text: str

    def render(self) -> str:
        return f"⟦{self.segment}#tn|{self.text}⟧"


def note_has_placeholder(text: str) -> bool:
    """Whether a note carries a ``<tN>`` tag: printed as is in the footnote, and the export's
    validation reports it as a leaked placeholder."""
    return _TAG.search(text) is not None


def _note_or_none(raw: str) -> str | None:
    # The model sees the source's <tN> tags and may quote one; a note has no markup to keep.
    text = clean_note_text(_TAG.sub("", raw))
    return text if text and len(text) <= TN_MAX_CHARS else None


def parse_translator_notes(raw: str) -> dict[int, str]:
    """``⟦n#tn|text⟧`` anywhere in a reply → {n: text}; the first note of a line wins, empty or
    runaway ones are dropped. Which ids are kept is the caller's choice (the lines it asked)."""
    out: dict[int, str] = {}
    for m in _TN.finditer(raw):
        text = _note_or_none(m.group(2))
        if text is not None:
            out.setdefault(int(m.group(1)), text)
    return out


def translator_note_of(notes: str) -> str | None:
    """The translator's note kept in a stored ``translation.notes`` string, if any."""
    found = parse_translator_notes(notes)
    return next(iter(found.values()), None)


def without_translator_note(notes: str) -> str:
    """A stored notes string with its translator's note taken out (utterance notes kept)."""
    return " ".join(_TN_BARE.sub("", _TN.sub("", notes)).split())


def with_translator_note(notes: str, segment: int, text: str | None) -> str:
    """Replace (or remove, with ``None``/empty) the translator's note of a stored notes string."""
    rest = without_translator_note(notes)
    clean = clean_note_text(text or "")
    if not clean:
        return rest
    return f"{rest} {TranslatorNote(segment, clean).render()}".strip()


def leaked_codes(text: str, source_text: str) -> list[str]:
    """Utterance and translator's note codes inside a line's text, but for the source's own."""
    source = unescape(source_text)
    # A book with a translator's note of its own ("⟦TN: …⟧"): the line holds it translated.
    own_tn = _TN_BARE.search(source) is not None
    return [
        c
        for m in _CODE.finditer(text)
        if unescape(c := m.group().strip()) not in source and not (own_tn and _TN_BARE.match(c))
    ]


def strip_note_codes(text: str, source_text: str) -> str:
    """``text`` without its ``leaked_codes``. A ``<tN>`` tag inside a code stays: the line could
    not be applied without it."""
    leaked = set(leaked_codes(text, source_text))
    if not leaked:
        return text

    def cut(m: re.Match[str]) -> str:
        if m.group().strip() not in leaked:
            return m.group()
        return "".join(t.group() for t in _TAG.finditer(m.group()))

    return _CODE.sub(cut, text).strip()


@dataclass(slots=True)
class ParsedLine:
    text: str
    notes: list[Note] = field(default_factory=list)
    tn: TranslatorNote | None = None  # only kept by the engine when the series has notes on

    def notes_text(self) -> str:
        parts = [n.render() for n in self.notes]
        if self.tn is not None:
            parts.append(self.tn.render())
        return " ".join(parts)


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
    in_unclosed_tn = False
    text = _TN_WRAPPED.sub(_unwrap_note, text)
    lines = [raw.strip().strip("`") for raw in text.splitlines()]
    lines = [ln for ln in lines if ln]
    ids = [int(m.group(1)) if (m := _LINE.match(ln)) else None for ln in lines]
    for i, line in enumerate(lines):
        if _UNRESOLVED.match(line):  # a reviewer's doubt, never book text (parse_unresolved)
            current = None
            in_unclosed_tn = False
            continue
        m = _LINE.match(line)
        if m:
            in_unclosed_tn = False
            current = int(m.group(1))
            body = m.group(2)
            if current in out:  # a duplicate id: keep the first, the model repeated itself
                current = None
                continue
            out[current] = ParsedLine("")
        elif in_unclosed_tn:
            # Skip continuation lines of a broken multiline translator's note until a closing ⟧
            # or the next [n] line, so a quoted word inside the note never leaks into the book.
            if "⟧" in line:
                in_unclosed_tn = False
            continue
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
        pl = out[current]
        if pl.tn is None and (bare := _TN_BARE.search(body)) and (tn := _note_or_none(bare[1])):
            pl.tn = TranslatorNote(current, tn)
        no_notes = _NOTE.sub("", body)
        if _TN_UNCLOSED.search(no_notes):
            in_unclosed_tn = True
            no_notes = _TN_UNCLOSED.sub("", no_notes)
        no_notes = _CODE.sub("", no_notes)  # an utterance note the model never closed
        clean = no_notes.replace("⟧", "").strip()
        pl.text = f"{pl.text} {clean}".strip() if pl.text else clean
        pl.notes.extend(notes)
    # A note names its line: it may sit on that line or on one of its own. Notes for lines the
    # reply does not have are dropped here; the engine drops those it did not ask for.
    for n, tn_text in parse_translator_notes(text).items():
        if n in out:
            out[n].tn = TranslatorNote(n, tn_text)
    return out


# Private-use stand-ins for a book's own ⟦ ⟧ while a reply goes through `parse_output`.
_SHIELD = str.maketrans("⟦⟧", "\ue000\ue001")
_UNSHIELD = str.maketrans("\ue000\ue001", "⟦⟧")


def parse_reply_text(ordinal: int, raw: str, source_text: str = "") -> str:
    """The book text of line ``ordinal`` from a reply that carries it alone (a JSON field), cut
    by the same rules as a ``[n] text ⟦notes⟧`` line; empty when nothing but notes is there.
    When the source line has ⟦ ⟧ of its own, only this app's codes are cut."""
    # One field is one line: a break inside it is not a new line to prove (see _continues).
    body = " ".join(part.strip() for part in raw.splitlines() if part.strip())
    own_brackets = "⟦" in source_text
    if own_brackets:
        body = strip_note_codes(body, source_text).translate(_SHIELD)
    if not body.startswith(f"[{ordinal}]"):
        body = f"[{ordinal}] {body}"
    line = parse_output(body).get(ordinal)
    # A note cut from the middle leaves the spaces of both its sides.
    out = re.sub(" {2,}", " ", line.text) if line is not None else ""
    return out.translate(_UNSHIELD) if own_brackets else out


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

    Models occasionally slip from ``“...”`` (or Japanese ``「...」``/``『...』``) to ``"..."``
    mid-chapter. Placeholder tags carry no attributes (only ``<tN>``/``</tN>``/``<tN/>``), so
    pairing straight quotes across the text cannot break markup; unbalanced counts are left
    untouched for QA to flag.
    """
    if '"' not in translated or not any(q in source_text for q in "“”「」『』"):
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
