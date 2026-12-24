"""Row models of the queries, and the helpers every query module shares."""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from yomiflow.infra.store.errors import NotFoundError, StoreError


class Row(BaseModel):
    model_config = ConfigDict(frozen=True)


class SeriesRow(Row):
    id: int
    name: str


class VolumeRow(Row):
    id: int
    series_id: int
    series_name: str
    ordinal: int
    title: str
    source_path: str
    source_sha256: str
    status: str
    created_at: str
    pipeline_version: int
    archived_at: str | None = None
    # "en" or "ja" (ADR-0018): kept as a ``source.lang`` event, so no migration; a volume
    # without one (every volume made before) is English.
    source_lang: str = "en"


class ChapterRow(Row):
    id: int
    volume_id: int
    ordinal: int
    doc_path: str
    title: str
    token_estimate: int


class SceneRow(Row):
    id: int
    chapter_id: int
    ordinal: int
    token_estimate: int


class SegmentRow(Row):
    id: int
    volume_id: int
    chapter_id: int
    scene_id: int
    ordinal: int
    doc_path: str
    doc_index: int
    kind: str
    source_text: str
    plain_text: str
    source_hash: str


class UtteranceRow(Row):
    segment_id: int
    idx: int
    kind: str
    text: str


class TranslationRow(Row):
    segment_id: int
    text: str
    origin: str
    model: str | None
    cache_key: str | None
    notes: str
    flag: str | None
    human_locked: bool
    locked_at: str | None
    updated_at: str
    raw_text: str | None = None  # machine text before replacement rules; None = same as text

    @property
    def base_text(self) -> str:
        """The text replacement rules start from, and what a model is shown to revise."""
        return self.text if self.raw_text is None else self.raw_text


class CacheEntry(Row):
    cache_key: str
    text: str
    notes: str
    model: str | None


class SceneTurnRow(Row):
    scene_id: int
    request: str
    response: str
    snapshot_hash: str
    model: str


class QaIssueRow(Row):
    id: int
    volume_id: int
    segment_id: int | None
    severity: str
    code: str
    message: str
    resolved: bool
    created_at: str


class JobRow(Row):
    id: int
    volume_id: int
    kind: str
    status: str
    progress: float
    message: str
    started_at: str
    finished_at: str | None
    # How a finished job ended, as data: a stable code ("translate", "pipeline_review"…) and its
    # numbers. The app decides and translates from these; `message` is the human summary.
    outcome: str | None = None
    outcome_data: dict[str, int | str] = Field(default_factory=dict)


class JobLogRow(Row):
    id: int
    job_id: int
    at: str
    progress: float
    message: str


class BadReplyRow(Row):
    """A model reply the app could not use (``bad_reply``)."""

    id: int
    at: str
    volume_id: int | None
    chapter_id: int | None
    scene_id: int | None
    purpose: str
    provider: str
    model: str
    problem: str
    reply: str


class CostSummary(Row):
    calls: int
    input_tokens: int
    output_tokens: int
    cache_hit_tokens: int
    cache_miss_tokens: int
    cost_usd: float


class SpeedSample(Row):
    calls: int
    latency_ms: int
    output_tokens: int


class CallRow(Row):
    """One model call as the monitor lists it (``llm_call``)."""

    id: int
    created_at: str  # when it ended
    volume_id: int | None
    chapter: int | None  # the chapter's number in its volume
    purpose: str
    provider: str
    model: str
    input_tokens: int
    cache_hit_tokens: int  # part of input_tokens
    output_tokens: int
    reasoning_tokens: int  # part of output_tokens
    cost_usd: float
    latency_ms: int
    attempts: int
    error: str | None
    error_code: str | None
    error_detail: str | None


class CallTotals(Row):
    calls: int
    failed: int
    input_tokens: int
    cache_hit_tokens: int
    output_tokens: int
    reasoning_tokens: int
    latency_ms: int
    cost_usd: float


class PurposeTotals(CallTotals):
    purpose: str


class TryRow(Row):
    """One refused try at a line (``translation_attempt``)."""

    segment_id: int
    created_at: str
    model: str | None
    error: str


def rowid(cur: sqlite3.Cursor) -> int:
    if cur.lastrowid is None:
        raise StoreError("insert returned no rowid")
    return cur.lastrowid


def one_row(row: sqlite3.Row | None, what: str) -> sqlite3.Row:
    if row is None:
        raise NotFoundError(what)
    return row


def id_marks(ids: Iterable[int]) -> str:
    """A JSON array bound as one parameter and expanded with json_each() for IN lists."""
    return json.dumps([int(i) for i in ids])


def nfc(text: str) -> str:
    """Precomposed Vietnamese: decomposed marks (some IMEs, pasted text, model output) slip past
    the font cmap check, glossary/QA matching and find-and-replace."""
    return unicodedata.normalize("NFC", text)


class HandEditRow(Row):
    segment_id: int
    volume_id: int
    source_hash: str
    plain_text: str
    text: str  # the reader's text
    machine_text: str | None  # the model's text they replaced (None = never translated by one)


class MachineLineRow(Row):
    segment_id: int
    plain_text: str
    text: str


class ChapterProgress(Row):
    chapter_id: int
    segments: int
    translated: int  # as volume_progress counts it: a --dry-run's echo is not translated
    open_issues: int = 0


class AttemptRow(Row):
    id: int
    segment_id: int
    text: str
    origin: str
    model: str | None
    created_at: str


class EventRow(Row):
    id: int
    volume_id: int | None
    kind: str
    payload: dict[str, Any]
    created_at: str


# ------------------------------------------------------------------ replacement rules
class RuleRow(Row):
    """A post-translation replacement rule; ``series_id`` None = applies to every series."""

    id: int
    series_id: int | None
    ordinal: int
    pattern: str
    replacement: str
    is_regex: bool = False
    case_sensitive: bool = False
    enabled: bool = True
    note: str = ""


# ------------------------------------------------------------------ batch jobs (Phase 4)
class BatchJobRow(BaseModel):
    id: int
    volume_id: int | None
    provider: str
    model: str
    purpose: str
    remote_id: str
    status: str
    request_count: int
    completed_count: int
    error: str | None
    created_at: str
    updated_at: str
