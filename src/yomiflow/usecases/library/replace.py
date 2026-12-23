"""Find and replace in the translations of a volume or series."""

from __future__ import annotations

import re
import sqlite3

from pydantic import BaseModel

from yomiflow.content.segment.placeholder import (
    from_searchable,
    to_searchable,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction
from yomiflow.usecases.library.hand_edit import preview_apply


class Replacement(BaseModel):
    segment_id: int
    volume_id: int
    ordinal: int
    before: str
    after: str
    error: str | None = None  # why it cannot be applied (placeholders would break)


MAX_REPLACEMENTS = 500


def find_replacements(
    conn: sqlite3.Connection,
    volume_ids: list[int],
    find: str,
    replace: str,
    *,
    ignore_case: bool = False,
    whole_word: bool = False,
) -> list[Replacement]:
    """Translations containing ``find`` (literal text, not a pattern) and what they would become.

    Locked and unlocked text alike: replacing is your own explicit act, applied as a hand edit.
    """
    if not find:
        return []
    body = re.escape(to_searchable(find))
    pattern = re.compile(
        rf"(?<!\w){body}(?!\w)" if whole_word else body, re.I if ignore_case else 0
    )
    out: list[Replacement] = []
    for vol in volume_ids:
        segs = repo.list_segments(conn, volume_id=vol)
        trs = repo.get_translations(conn, [s.id for s in segs])
        for s in segs:
            tr = trs.get(s.id)
            if tr is None or not pattern.search(shown := to_searchable(tr.text)):
                continue
            after = from_searchable(pattern.sub(lambda _m: replace, shown))
            out.append(
                Replacement(
                    segment_id=s.id,
                    volume_id=vol,
                    ordinal=s.ordinal,
                    before=tr.text,
                    after=after,
                    error=preview_apply(s.source_text, after),
                )
            )
            if len(out) >= MAX_REPLACEMENTS:
                return out
    return out


def apply_replacements(
    conn: sqlite3.Connection, picked: list[Replacement], *, lock: bool = False
) -> tuple[int, int]:
    """Write previewed replacements; returns (applied, skipped).

    A line stays what it was (machine text stays unlocked; a hand edit stays locked) unless
    ``lock``, which writes every line as a locked hand edit (release audit 2026-12-15).

    A row is skipped when it is invalid or the text changed since the preview, so a replace
    never overwrites something newer than what you looked at.
    """
    applied = skipped = 0
    # One write transaction: a hand edit landing between the check and the write would
    # otherwise be overwritten by a replacement computed from the older text.
    with transaction(conn):
        for r in picked:
            current = repo.get_translations(conn, [r.segment_id]).get(r.segment_id)
            if (
                r.error is not None
                or r.after == r.before  # nothing changes: do not lock the line for nothing
                or current is None
                or current.text != r.before
            ):
                skipped += 1
                continue
            if lock or current.human_locked:
                repo.set_human_translation(conn, segment_id=r.segment_id, text=r.after)
            else:
                repo.replace_unlocked_text(conn, segment_id=r.segment_id, text=r.after)
            applied += 1
    return applied, skipped
