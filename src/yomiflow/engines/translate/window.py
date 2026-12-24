"""A few lines of a scene with what a model needs to redo them, without replaying the chapter."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from yomiflow.content.bible.model import Edge
from yomiflow.engines.lines import parse_notes
from yomiflow.engines.translate.state import Ctx
from yomiflow.infra.store import repo


@dataclass(frozen=True)
class LineWindow:
    chapter: repo.ChapterRow
    segs: list[repo.SegmentRow]  # the asked lines and their neighbours, in order
    translations: dict[int, repo.TranslationRow]
    edges: list[Edge]  # address pairs in force between the people these lines involve


def line_window(
    conn: sqlite3.Connection,
    ctx: Ctx,
    scene: repo.SceneRow,
    segs: Sequence[repo.SegmentRow],
    targets: Iterable[int],
    radius: int,
) -> LineWindow:
    """The lines of ``segs`` within ``radius`` of a target (segment ids), and who is there: the
    characters named, the narrator, and the speakers noted on the translations."""
    asked = set(targets)
    keep: set[int] = set()
    for i, seg in enumerate(segs):
        if seg.id in asked:
            keep.update(range(max(0, i - radius), min(len(segs), i + radius + 1)))
    window = [segs[i] for i in sorted(keep)]
    chapter = repo.get_chapter(conn, scene.chapter_id)
    trs = repo.get_translations(conn, [s.id for s in window])
    present = ctx.bible.present_characters(" ".join(s.plain_text for s in window))
    narrator = ctx.bible.narrator_at(ctx.volume.ordinal, chapter.ordinal)
    if narrator:
        present.add(narrator)
    for tr in trs.values():
        for note in parse_notes(tr.notes or ""):
            for code in (note.speaker, note.addressee):
                who = ctx.bible.character(code)
                if who is not None:
                    present.add(who.id)
    at = (ctx.volume.ordinal, chapter.ordinal)
    edges = (
        ctx.bible.edges_for(present, (*at, window[0].ordinal), (*at, window[-1].ordinal))
        if window
        else []
    )
    return LineWindow(chapter, window, trs, edges)


def utterance_ids(conn: sqlite3.Connection, segs: Sequence[repo.SegmentRow]) -> list[str]:
    """The speech of these lines as the prompts name it: ``12#1``, ``12#2(nghĩ)``."""
    ordinal_of = {s.id: s.ordinal for s in segs}
    return [
        f"{ordinal_of[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
        for u in repo.list_utterances(conn, list(ordinal_of))
    ]
