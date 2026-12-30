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
    return _draft_hash(segs, repo.get_translations(conn, [s.id for s in segs]))


def _draft_hash(segs: list[repo.SegmentRow], trs: dict[int, repo.TranslationRow]) -> str:
    # The translator's note is left out (only when there is one, so older checkpoints hold):
    # refine never touches it, and editing it by hand must not pay for a second refine.
    # Old text is marked: refine leaves it out, so the same words translated anew are unread.
    parts = [
        f"{s.id}\x1f{t.text}\x1f{_without_tn(t.notes)}\x1f{int(t.human_locked)}"
        + ("\x1fold" if t.flag in repo.OLD_TEXT_FLAGS and not t.human_locked else "")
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


REFINED_EVENT = "refine.scene"


def refined_drafts(conn: sqlite3.Connection, volume_id: int, tag: str) -> set[tuple[int, str]]:
    """(scene id, draft hash) pairs a refine pass with ``tag`` already left behind."""
    return {(scene, draft) for scene, draft, by in _refined(conn, volume_id) if by == tag}


def _refined(conn: sqlite3.Connection, volume_id: int) -> set[tuple[int, str, str]]:
    return {
        (ev["scene_id"], ev["draft"], str(ev.get("tag")))
        for ev in repo.list_events(conn, volume_id=volume_id, kind=REFINED_EVENT)
        if isinstance(ev.get("scene_id"), int) and isinstance(ev.get("draft"), str)
    }


def mark_refined(
    conn: sqlite3.Connection, volume_id: int, scene: int, draft: str, tag: str
) -> None:
    """Checkpoint: the pass kept under ``tag`` has read this text of the scene."""
    repo.add_event(
        conn,
        volume_id=volume_id,
        kind=REFINED_EVENT,
        payload={"scene_id": scene, "tag": tag, "draft": draft},
    )


CHAPTER_KEYS_EVENT = "review.chapter_keys"


def chapter_keys(conn: sqlite3.Connection, volume_id: int) -> dict[int, int]:
    """Chapter → the id it goes by in the keys of stored review answers, where that is not its
    own: the chapter it was before a reimport."""
    last = repo.latest_event(conn, volume_id=volume_id, kind=CHAPTER_KEYS_EVENT) or {}
    return {int(now): was for now, was in last.get("chapters", {}).items()}


class ScenesRead:
    """The scenes refine passes have read as they stand. A scene the AI review then edits stays
    read, or the next run would proofread, and pay for, the review's own work."""

    def __init__(self, conn: sqlite3.Connection, volume_id: int) -> None:
        self._volume_id = volume_id
        self._drafts, self._hand = self._now(conn)
        self._tags: dict[int, set[str]] = {}
        for scene, draft, tag in _refined(conn, volume_id):
            if self._drafts.get(scene) == draft:
                self._tags.setdefault(scene, set()).add(tag)

    def tags(self, scene: int) -> set[str]:
        """The passes that have read the scene as it stands."""
        return self._tags.get(scene, set())

    def _now(self, conn: sqlite3.Connection) -> tuple[dict[int, str], dict[int, set[str]]]:
        scenes: dict[int, list[repo.SegmentRow]] = {}
        for seg in repo.list_segments(conn, volume_id=self._volume_id):
            scenes.setdefault(seg.scene_id, []).append(seg)
        trs = repo.get_translations(conn, [s.id for segs in scenes.values() for s in segs])
        drafts = {scene: _draft_hash(segs, trs) for scene, segs in scenes.items()}
        hand = {
            scene: {t.text for s in segs if (t := trs.get(s.id)) and t.human_locked}
            for scene, segs in scenes.items()
        }
        return drafts, hand

    def keep(self, conn: sqlite3.Connection) -> None:
        """Mark the scenes edited since the last call, in the caller's transaction. One the reader
        edited meanwhile is to be read again, as after any hand edit."""
        now, hand = self._now(conn)
        for scene, tags in self._tags.items():
            if hand[scene] != self._hand[scene]:
                continue
            if now[scene] != self._drafts[scene]:
                for tag in sorted(tags):
                    mark_refined(conn, self._volume_id, scene, now[scene], tag)
        self._drafts = now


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
