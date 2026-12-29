"""What a reimport keeps of paid reading: a scene refined and the doubts left in it, a chapter
scored or read, a finding the reader dismissed. All of it is stored under ids, and a reimported
volume has new ones."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Mapping

from yomiflow.engines.qa.volume_checks import UNRESOLVED_EVENT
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

    for event in repo.list_events(conn, volume_id=old_volume, kind=UNRESOLVED_EVENT):
        moved_ids = {
            part: {
                str(lines[int(i)]): v for i, v in (event.get(part) or {}).items() if int(i) in lines
            }
            for part in ("reviewed", "doubts")
        }
        repo.add_event(conn, volume_id=new_volume, kind=UNRESOLVED_EVENT, payload=moved_ids)

    # Scores and readings are found by everything the model was shown, so a chapter that changed
    # finds none; what is left to say is which old chapter the ids in those keys mean.
    chapters: dict[int, set[int]] = {}
    for was, now in lines.items():
        chapters.setdefault(new[now].chapter_id, set()).add(old[was].chapter_id)
    keys = chapter_keys(conn, old_volume)
    parts = Counter(was for whole in chapters.values() for was in whole)
    # A chapter split in two is neither half, even when both read the same.
    same = {
        now: was
        for now, whole in chapters.items()
        for was in whole
        if len(whole) == 1 and parts[was] == 1
    }
    payload = {"chapters": {str(now): keys.get(was, was) for now, was in same.items()}}
    repo.add_event(conn, volume_id=new_volume, kind=CHAPTER_KEYS_EVENT, payload=payload)
    for event in repo.list_events(conn, volume_id=old_volume, kind=SCORE_EVENT):
        repo.add_event(conn, volume_id=new_volume, kind=SCORE_EVENT, payload=event)
    number = {c.id: c.ordinal for c in repo.list_chapters(conn, new_volume)}
    # An answer is found again only where the request says the same, line numbers included: its
    # findings are about the lines of those numbers, whichever of two equal lines came from where.
    now_of = {was: now for now, was in same.items()}
    at = {(s.chapter_id, s.ordinal): s for s in new.values()}
    for event in repo.list_events(conn, volume_id=old_volume, kind=READ_EVENT):
        findings = event.get("findings", [])
        moved = []
        for f in findings:
            about = old.get(f["segment_id"])
            line = about and at.get((now_of.get(about.chapter_id, 0), about.ordinal))
            if line:
                place = {
                    "segment_id": line.id,
                    "chapter_id": line.chapter_id,
                    "chapter": number[line.chapter_id],
                }
                moved.append({**f, **place})
        if len(moved) < len(findings):
            continue
        repo.add_event(
            conn, volume_id=new_volume, kind=READ_EVENT, payload={**event, "findings": moved}
        )
    reset = repo.newest_event_id(conn, old_volume, repo.VOLUME_RESET)
    for event in repo.list_events(conn, volume_id=old_volume, kind=DISMISSED_EVENT, after_id=reset):
        if (there := lines.get(event["segment_id"])) is not None:
            repo.add_event(
                conn,
                volume_id=new_volume,
                kind=DISMISSED_EVENT,
                payload={**event, "segment_id": there},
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
    now_scenes = by_scene(new)
    for scene, ids in by_scene(old).items():
        there = next((new[lines[i]].scene_id for i in ids if i in lines), None)
        if there is None or len(now_scenes[there]) != len(ids):
            continue
        # A line without a translation is not in ``lines``: its source says it is the same.
        if any(
            lines.get(a, b) != b
            or texts.get(a) != texts.get(b)
            or old[a].source_text != new[b].source_text
            for a, b in zip(ids, now_scenes[there], strict=True)
        ):
            continue
        for tag in sorted(read.tags(scene)):
            mark_refined(conn, new_volume, there, draft_hash(conn, there), tag)
