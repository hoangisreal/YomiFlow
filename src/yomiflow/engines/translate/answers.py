"""A scene's stored lines as the model sent them, and notes merged into them."""

from __future__ import annotations

import hashlib
import re
import sqlite3

from yomiflow.engines.lines import (
    TranslatorNote,
    parse_notes,
    parse_translator_notes,
    translator_note_of,
    without_translator_note,
)
from yomiflow.engines.translate.parse import (
    ParsedLine,
)
from yomiflow.infra.store import repo


def _without_tn(notes: str) -> str:
    return notes if translator_note_of(notes) is None else without_translator_note(notes)


def draft_hash(conn: sqlite3.Connection, scene_id: int) -> str:
    """Digest of a scene's current translations (text, notes, lock) for refine checkpoints.

    Refine is keyed on the draft it last left behind, not on the bible digest: a glossary edit
    must not re-refine the whole volume, while a re-translated or hand-edited scene must.
    """
    segs = repo.list_segments(conn, scene_id=scene_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    # The translator's note is left out (only when there is one, so older checkpoints hold):
    # refine never touches it, and editing it by hand must not pay for a second refine.
    parts = [
        f"{s.id}\x1f{t.text}\x1f{_without_tn(t.notes)}\x1f{int(t.human_locked)}"
        if (t := trs.get(s.id))
        else ""
        for s in segs
    ]
    return hashlib.sha256("\x1e".join(parts).encode()).hexdigest()[:24]


def scene_answer(conn: sqlite3.Connection, segs: list[repo.SegmentRow]) -> str:
    """A scene as an assistant turn: ``[n] text notes`` per translated line, as the book has it.

    base_text, not text: the replayed answer is the model's own (pre-rules) text; replaying rule
    output would teach it the rewritten words, and the rules would then apply to them twice.
    """
    fresh = repo.get_translations(conn, [s.id for s in segs])
    return "\n".join(
        f"[{s.ordinal}] {t.base_text}" + (f" {t.notes}" if t.notes else "")
        for s in segs
        if (t := fresh.get(s.id)) is not None
    )


_ANSWER_LINE = re.compile(r"^\[(\d+)\] ", re.MULTILINE)
_TRAILING_NOTES = re.compile(r"(?:\s*⟦[^⟧]*⟧)+\s*$")


def answer_lines(response: str) -> dict[int, str]:
    """Ordinal → text of a stored scene answer (the inverse of ``scene_answer``, notes cut)."""
    marks = list(_ANSWER_LINE.finditer(response))
    out: dict[int, str] = {}
    # Sliced after the None is added: a scene the model answered with nothing has no marks at all.
    for m, nxt in zip(marks, [*marks, None][1:], strict=True):
        body = response[m.end() : nxt.start() if nxt else len(response)].rstrip("\n")
        out[int(m.group(1))] = _TRAILING_NOTES.sub("", body)
    return out


def refined_drafts(conn: sqlite3.Connection, volume_id: int, tag: str) -> set[tuple[int, str]]:
    """(scene id, draft hash) pairs a refine pass with ``tag`` already left behind."""
    return {
        (ev["scene_id"], ev["draft"])
        for ev in repo.list_events(conn, volume_id=volume_id, kind="refine.scene")
        if ev.get("tag") == tag
        and isinstance(ev.get("scene_id"), int)
        and isinstance(ev.get("draft"), str)
    }


def merge_notes(old: str, line: ParsedLine) -> str:
    """The fixed line's notes, completed with stored ones for utterances it left out.

    Pronoun QA reads the notes; a reply that drops them would make the warning vanish without
    the pronoun being fixed. The stored translator's note is kept as it is: notes come from the
    translation pass only (ADR-0019), so a fix, review or refine reply neither adds, rewrites
    nor drops one.
    """
    have = {(n.segment, n.utterance) for n in line.notes}
    kept = [n for n in parse_notes(old) if (n.segment, n.utterance) not in have]
    merged = " ".join(n.render() for n in sorted([*line.notes, *kept], key=lambda n: n.utterance))
    stored = next(iter(parse_translator_notes(old).items()), None)
    if stored is None:
        return merged
    return f"{merged} {TranslatorNote(*stored).render()}".strip()
