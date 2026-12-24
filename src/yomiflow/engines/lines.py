"""One translated line as it is stored: its text check, its ⟦…⟧ codes and its notes.

Shared by the engines: ``translate/`` writes these lines and ``qa/`` reads them back."""

from __future__ import annotations

import re
from dataclasses import dataclass

from yomiflow.content.epub.markup import XML_BAD
from yomiflow.content.segment.placeholder import (
    PlaceholderError,
    mend,
    skeleton_from_text,
    unescape,
    validate,
)

TAG_RE = re.compile(r"<\s*(/?)\s*t(\d+)\s*(/?)\s*>")
NOTE_RE = re.compile(r"⟦\s*([^⟧]*?)\s*⟧")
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
BARE_TN_RE = re.compile(r"⟦\s*tn\s*[|:]\s*([^⟧\n]*?)\s*⟧", re.IGNORECASE)


# Exactly the codes this app writes, closed or not. Text stored by v0.1.3's AI review can hold
# them, and there "cut every ⟦…⟧" would be too much: a book may use the brackets itself.
# An unclosed code ends at a tag or a sentence mark too: what is glued to it is the book's.
CODE_RE = re.compile(
    r"\s*⟦\s*(?:(?:\d+\s*#\s*)?tn\s*[|:][^⟧]*(?:⟧|$)"
    r"|\d+\s*#\s*\d+\s*\|(?:[^⟦⟧]*⟧|[^\s⟦⟧“”\"<.,!?…]*))",
    re.IGNORECASE,
)


# What the prompt asks for and QA warns about (ADR-0019).
TRANSLATOR_NOTE_MAX_WORDS = 40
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
    return TAG_RE.search(text) is not None


def note_or_none(raw: str) -> str | None:
    # The model sees the source's <tN> tags and may quote one; a note has no markup to keep.
    text = clean_note_text(TAG_RE.sub("", raw))
    return text if text and len(text) <= TN_MAX_CHARS else None


def parse_translator_notes(raw: str) -> dict[int, str]:
    """``⟦n#tn|text⟧`` anywhere in a reply → {n: text}; the first note of a line wins, empty or
    runaway ones are dropped. Which ids are kept is the caller's choice (the lines it asked)."""
    out: dict[int, str] = {}
    for m in _TN.finditer(raw):
        text = note_or_none(m.group(2))
        if text is not None:
            out.setdefault(int(m.group(1)), text)
    return out


def translator_note_of(notes: str) -> str | None:
    """The translator's note kept in a stored ``translation.notes`` string, if any."""
    found = parse_translator_notes(notes)
    return next(iter(found.values()), None)


def without_translator_note(notes: str) -> str:
    """A stored notes string with its translator's note taken out (utterance notes kept)."""
    return " ".join(BARE_TN_RE.sub("", _TN.sub("", notes)).split())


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
    own_tn = BARE_TN_RE.search(source) is not None
    return [
        c
        for m in CODE_RE.finditer(text)
        if unescape(c := m.group().strip()) not in source and not (own_tn and BARE_TN_RE.match(c))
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
        return "".join(t.group() for t in TAG_RE.finditer(m.group()))

    return CODE_RE.sub(cut, text).strip()


def parse_notes(raw: str) -> list[Note]:
    notes = []
    for body in NOTE_RE.findall(raw):
        m = _NOTE_BODY.match(body.strip())
        if m:
            notes.append(
                Note(int(m.group(1)), int(m.group(2)), m.group(3), m.group(4), m.group(5) or None)
            )
    return notes


def mend_line(source_text: str, translated: str) -> str | None:
    """A line whose only fault is its placeholders, put right by the source (or None)."""
    fixed = mend(source_text, translated)
    return fixed if fixed is not None and check_line(source_text, fixed) is None else None


def check_line(source_text: str, translated: str) -> str | None:
    """Problem description for a translated line, or None when it can be applied."""
    if not translated.strip():
        return "trống"
    try:
        validate(skeleton_from_text(source_text), translated)
    except PlaceholderError as exc:
        return "; ".join(exc.problems)
    return None
