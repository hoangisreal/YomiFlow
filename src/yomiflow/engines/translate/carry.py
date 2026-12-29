"""What a reimport keeps of paid reading: a scene refined, a chapter scored or read, a finding
the reader dismissed. All of it is stored under ids, and a reimported volume has new ones."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping

from yomiflow.engines.translate.answers import (
    CHAPTER_KEYS_EVENT,
    ScenesRead,
    chapter_keys,
    draft_hash,
    mark_refined,
)
from yomiflow.engines.translate.audit import SCORE_EVENT
from yomiflow.engines.translate.choices import DISMISSED_EVENT
from yomiflow.engines.translate.reading import READ_EVENT
from yomiflow.infra.store import repo


def carry_reviews(
    conn: sqlite3.Connection, *, old_volume: int, new_volume: int, lines: Mapping[int, int]
) -> None:
    """``lines``: segment of the old volume → the new segment that holds its translation. In the
    caller's transaction, once the new volume has its final text."""
    old = {s.id: s for s in repo.list_segments(conn, volume_id=old_volume)}
    new = {s.id: s for s in repo.list_segments(conn, volume_id=new_volume)}
    _carry_refined(conn, old, new, new_volume, lines, ScenesRead(conn, old_volume))

    # Scores and readings are found by everything the model was shown, so a chapter that changed
    # finds none; what is left to say is which old chapter the ids in those keys mean.
    chapters: dict[int, set[int]] = {}
    for was, now in lines.items():
        chapters.setdefault(new[now].chapter_id, set()).add(old[was].chapter_id)
    keys = chapter_keys(conn, old_volume)
    same = {now: was.pop() for now, was in chapters.items() if len(was) == 1}
    payload = {"chapters": {str(now): keys.get(was, was) for now, was in same.items()}}
    repo.add_event(conn, volume_id=new_volume, kind=CHAPTER_KEYS_EVENT, payload=payload)
    for event in repo.list_events(conn, volume_id=old_volume, kind=SCORE_EVENT):
        repo.add_event(conn, volume_id=new_volume, kind=SCORE_EVENT, payload=event)
    for event in repo.list_events(conn, volume_id=old_volume, kind=READ_EVENT):
        findings = event.get("findings", [])
        if any(f["segment_id"] not in lines for f in findings):
            continue  # about a line that is gone: that part reads otherwise now
        there = [new[lines[f["segment_id"]]] for f in findings]
        moved = [
            {**f, "segment_id": s.id, "chapter_id": s.chapter_id}
            for f, s in zip(findings, there, strict=True)
        ]
        repo.add_event(
            conn, volume_id=new_volume, kind=READ_EVENT, payload={**event, "findings": moved}
        )
    reset = repo.newest_event_id(conn, old_volume, repo.VOLUME_RESET)
    for event in repo.list_events(conn, volume_id=old_volume, kind=DISMISSED_EVENT, after_id=reset):
        if (line := lines.get(event["segment_id"])) is not None:
            repo.add_event(
                conn,
                volume_id=new_volume,
                kind=DISMISSED_EVENT,
                payload={**event, "segment_id": line},
            )


def _carry_refined(
    conn: sqlite3.Connection,
    old: Mapping[int, repo.SegmentRow],
    new: Mapping[int, repo.SegmentRow],
    new_volume: int,
    lines: Mapping[int, int],
    read: ScenesRead,
) -> None:
    """Scenes with the same lines and the same text stay read."""

    def by_scene(segs: Mapping[int, repo.SegmentRow]) -> dict[int, list[int]]:
        scenes: dict[int, list[int]] = {}
        for s in segs.values():
            scenes.setdefault(s.scene_id, []).append(s.id)
        return scenes

    texts = {i: t.text for i, t in repo.get_translations(conn, [*old, *new]).items()}
    now_scenes = {tuple(ids): scene for scene, ids in by_scene(new).items()}
    for scene, ids in by_scene(old).items():
        moved = tuple(lines.get(i, 0) for i in ids)
        there = now_scenes.get(moved)
        if there is None or any(
            texts.get(a) != texts.get(b) for a, b in zip(ids, moved, strict=True)
        ):
            continue
        for tag in sorted(read.tags(scene)):
            mark_refined(conn, new_volume, there, draft_hash(conn, there), tag)
