"""How far the AI review of a volume got, so that a stopped one goes on there (ADR-0023).

One ``event`` row for each volume, replaced after every reply that was carried out. It counts only
while the volume's text is what it was then: a line rewritten in between starts a new cycle. The
last two steps, the scores and the whole read, keep every answer in events of their own.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Collection
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from yomiflow.content.bible.io import load_bible
from yomiflow.engines.translate.answers import ScenesRead
from yomiflow.engines.translate.reviewer import ConsistencyFinding, ResolvedAction, ResolveState
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction

CYCLE_EVENT = "review.cycle"

CycleStep = Literal["edit", "resolve", "redo", "recheck", "consistency", "audit", "done"]


class CycleState(BaseModel):
    """What is done and what it came to; ``step`` is the one to do next."""

    key: str  # what was asked for: see ``cycle_key``
    text: str = ""  # digest of the translation when this was stored
    hand: str = ""  # of the hand edits when the cycle began: one made since is not its own work
    step: CycleStep = "edit"
    resolve: ResolveState = Field(default_factory=ResolveState)  # of the loop under way
    # Lines to translate again, with the newest answer they had: a line with a newer one had its
    # turn, also when that was refused or the program was killed before it could say so.
    redo: dict[int, int] = Field(default_factory=dict)
    editor_edits: int = 0
    rounds_run: int = 0
    rejected: int = 0
    actions: list[ResolvedAction] = Field(default_factory=list)
    redo_rounds: int = 0
    redo_written: int = 0
    findings: list[ConsistencyFinding] = Field(default_factory=list)
    unanswered: bool = False  # the model gave no usable answer about some lines


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:24]


def cycle_key(conn: sqlite3.Connection, volume_id: int, options: dict[str, Any]) -> str:
    """Another model, other steps or checks, or a changed notebook ask for another review.
    A new version of the app does not: what the old one did is done."""
    series = repo.get_volume(conn, volume_id).series_id
    off = sorted(repo.qa_rules_off(conn, series))
    return _digest(sorted(options.items()), load_bible(conn, series).model_dump_json(), off)


def _text(conn: sqlite3.Connection, volume_id: int, without: Collection[int]) -> str:
    ids = [s.id for s in repo.list_segments(conn, volume_id=volume_id) if s.id not in without]
    trs = repo.get_translations(conn, ids)
    return _digest([(i, t.text, t.notes, t.flag, t.human_locked) for i, t in sorted(trs.items())])


def hand_edits(conn: sqlite3.Connection, volume_id: int) -> str:
    ids = [s.id for s in repo.list_segments(conn, volume_id=volume_id)]
    trs = repo.get_translations(conn, ids)
    return _digest([(i, t.text) for i, t in sorted(trs.items()) if t.human_locked])


def save_cycle(
    conn: sqlite3.Connection, volume_id: int, state: CycleState, read: ScenesRead
) -> None:
    state.text = _text(conn, volume_id, state.redo)
    texts = {"__all__": {"before", "after"}}  # the action's own event has them
    payload = state.model_dump(
        mode="json", exclude={"actions": texts, "resolve": {"actions": texts}}
    )
    with transaction(conn):
        repo.replace_event(conn, volume_id=volume_id, kind=CYCLE_EVENT, payload=payload)
        read.keep(conn)


def load_cycle(conn: sqlite3.Connection, volume_id: int) -> CycleState | None:
    """The newest cycle, finished or not, when the text is still the one it left."""
    payload = repo.latest_event(conn, volume_id=volume_id, kind=CYCLE_EVENT)
    if payload is None:
        return None
    try:
        state = CycleState.model_validate(payload)
    except ValidationError:  # stored by another version of the app
        return None
    same = state.hand == hand_edits(conn, volume_id)
    return state if same and state.text == _text(conn, volume_id, state.redo) else None
