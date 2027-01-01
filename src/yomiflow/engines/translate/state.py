"""What a Phase 2 run knows: its model route, its counters, its settings for one volume."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

from yomiflow.content.bible.model import (
    Bible,
    NounBank,
)
from yomiflow.engines.translate.core_v2 import CorePlan
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    MissingAPIKeyError,
)
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo

RefineMode = Literal["editor", "session"]  # one pass
EditMode = Literal["session", "editor", "both"]  # what a reader picks; both: one after the other
RefinePolicy = Literal["all", "flagged", "dialogue", "findings"]
FixMode = Literal["pronoun", "redo"]


# One per "retranslate the affected scenes": the notebook digest and the scenes to redo.
BIBLE_REDO_EVENT = "bible.redo"
ABORT_ERRORS = (FatalProviderError, BudgetExceededError, MissingAPIKeyError)
# A full disk or a broken database: no other reply could be saved either. Any other error (one
# chapter's odd text) stays with its chapter, or every rerun would stop the book at that point.
SAVE_ERRORS = (sqlite3.Error, OSError)

Progress = Callable[[float, str], None]


class RunStats(BaseModel):
    scenes: int = 0
    scenes_reused: int = 0
    segments_written: int = 0
    segments_cached: int = 0
    segments_failed: int = 0
    segments_locked: int = 0
    segments_rescued: int = 0  # failed in their scene, then translated on their own (rescue.py)
    fallback_scenes: int = 0
    model_switches: int = 0  # account errors that moved the job to the next model of the route
    # Lines asked for by id (retranslate-lines, job "segments") that were not sent: hand edits,
    # lines with no translation yet (translate them instead), ids of no line of the volume.
    skipped_locked: int = 0
    skipped_untranslated: int = 0
    skipped_missing: int = 0
    segments_sent: int = 0  # the lines that were sent (job "segments"), whatever came back
    # Refine/review: editor lines written vs refused by the guards (the draft is kept; refused
    # lines are also counted in segments_failed, as before).
    edits_accepted: int = 0
    edits_rejected: int = 0

    def plus(self, other: RunStats) -> RunStats:
        """Both runs together."""
        return RunStats(**{k: n + getattr(other, k) for k, n in self.model_dump().items()})


@dataclass(frozen=True)
class RouteEntry:
    """One model of a translate route; ``family`` keeps refusals away from the same vendor."""

    runner: LLMRunner
    model: str
    family: str = ""

    @property
    def label(self) -> str:
        """``provider:model``, the form the user writes in config.toml and the API."""
        return f"{self.runner.provider.name}:{self.model}"


SwitchReason = Literal["user", "account_error"]


@dataclass(frozen=True)
class RouteState:
    models: list[str]  # provider:model
    active: int
    pending: list[str] | None
    budget: Budget  # the job's cap: models switched in must spend from the same one


@dataclass
class Ctx:
    volume: repo.VolumeRow
    bible: Bible
    digest: str
    system: str
    force: frozenset[int]  # scene ids to re-translate even if a checkpoint exists
    use_cache: bool
    lang: str = "en"  # the volume's source language (ADR-0018)
    # Pronoun-fix mode: scene id → segment id → QA findings. Scenes are only replayed and
    # patched, never translated afresh.
    fix: dict[int, dict[int, list[str]]] | None = None
    preview: list[str] | None = None  # a single requested line; do not write through
    fix_mode: FixMode = "pronoun"  # "redo": translate the lines again (selected by the user)
    # Session self-review (refine --mode session): scene id → segment id → QA hints, and the
    # checkpoint tag. Like ``fix``, scenes are only replayed, never translated afresh.
    review: dict[int, dict[int, list[str]]] | None = None
    review_tag: str = ""
    noun_bank: NounBank | None = None
    plan: CorePlan | None = None


# Sessions in which the primary failed, with no success yet, before the run stops.
PRIMARY_BREAKER = 3
# Scenes in a row that could not reach the model at all (after retries) before the run pauses
# with "mất mạng" instead of failing every remaining scene.
NETWORK_DOWN_SCENES = 3
# Scenes in a row answered without a single requested line before the job leaves that model: a
# subscription agent can keep sending a notice as its "answer" (138 calls in one real run), and
# each such scene fails all its lines.
SILENT_SCENES = 3
# How much of such an answer the error quotes: enough to recognise a vendor's notice.
SILENT_QUOTE = 160
