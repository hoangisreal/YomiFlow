"""Blind comparison of two models on one sample chapter (ADR-0020)."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.base import model_family
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import backup_db, open_db, transaction
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    volume_budget,
)

# A sample chapter is real prose, not a cover, contents page or credits: enough text (also beside
# the book's longest chapter: a one-page foreword says little about the voice), lines longer than
# a list of titles, most of them ending like sentences.
SAMPLE_MIN_CHARS = 500
SAMPLE_MIN_AVG_CHARS = 25
SAMPLE_MIN_OF_LONGEST = 0.05
_SENTENCE_LINE = re.compile(r"[.!?…:—。！？」』”’\"')）]\s*$")
_IMPRINT = re.compile(r"\bISBN\b|©|\bcopyright\b.*\b(19|20)\d\d\b", re.IGNORECASE)


class SampleChoice(BaseModel):
    chapter_id: int
    title: str  # the chapter's heading, else "#<ordinal>"
    share: float  # of the volume's source text, to price the trial


def _is_prose(lines: list[str]) -> bool:
    sentences = sum(1 for line in lines if _SENTENCE_LINE.search(line))
    return (
        sum(map(len, lines)) >= SAMPLE_MIN_AVG_CHARS * len(lines)
        and sentences * 2 >= len(lines)
        and not any(_IMPRINT.search(line) for line in lines)
    )


def sample_chapter(settings: Settings, volume_id: int) -> SampleChoice:
    """The chapter a trial translation uses: the first one that reads like prose (else the
    longest), so the reader judges the voice before paying for the volume."""
    with open_db(settings.db_path) as conn:
        chapters = repo.list_chapters(conn, volume_id)
        texts: dict[int, list[str]] = {c.id: [] for c in chapters}
        for s in repo.list_segments(conn, volume_id=volume_id):
            texts.setdefault(s.chapter_id, []).append(s.plain_text)
    sizes = {cid: sum(map(len, lines)) for cid, lines in texts.items() if lines}
    total = sum(sizes.values())
    if not total:
        raise coded(ValueError("tập này không có chữ để dịch"), "volume_no_text")
    enough = max(SAMPLE_MIN_CHARS, SAMPLE_MIN_OF_LONGEST * max(sizes.values()))
    # Reading order.
    prose = (cid for cid, size in sizes.items() if size >= enough and _is_prose(texts[cid]))
    pick = next(prose, max(sizes, key=lambda cid: sizes[cid]))
    ch = next(c for c in chapters if c.id == pick)
    return SampleChoice(
        chapter_id=pick, title=ch.title.strip() or f"#{ch.ordinal}", share=sizes[pick] / total
    )


# ADR-0020: the sample chapter is translated by two models, each in a scratch copy of the
# database, and shown as A and B in an order drawn here; which model wrote which side is told
# only once the reader has picked. The volume's own translations are never touched.
COMPARE_RUN_EVENT = "compare.run"
COMPARE_PICK_EVENT = "compare.pick"
# llm_call.purpose prefix: a comparison's cost is counted apart from the volume's translation.
COMPARE_PURPOSE = "compare."
CompareLabel = Literal["A", "B"]
CompareChoice = Literal["A", "B", "same"]
COMPARE_LABELS: tuple[CompareLabel, CompareLabel] = ("A", "B")


class CompareSide(BaseModel):
    model: str  # provider:model
    cost_usd: float  # what this side's translation cost (0 when served from the cache)
    failed: int  # lines the model gave no usable text for


class CompareLine(BaseModel):
    segment_id: int
    source: str  # the English line as plain text (placeholder tags stay in a and b)
    a: str | None  # None: no usable line from that model
    b: str | None


class CompareVerdict(BaseModel):
    """The reader's pick and, now that it is made, which model wrote each side."""

    run_id: int
    volume_id: int
    chapter: str
    choice: CompareChoice
    winner: str | None  # model of the side picked; None for "about the same"
    A: CompareSide
    B: CompareSide
    picked_at: str


class CompareRun(BaseModel):
    """One finished comparison. Until ``verdict`` is set nothing here says which model is A:
    ``models`` is sorted by name and the per-side cost (a hint at the model) is held back."""

    run_id: int
    volume_id: int
    chapter_id: int
    chapter: str
    created_at: str
    models: list[str]
    cost_usd: float  # both sides together
    lines: list[CompareLine]
    verdict: CompareVerdict | None


class CompareState(BaseModel):
    run: CompareRun | None  # the volume's latest comparison
    series_last: CompareVerdict | None  # the latest pick on any volume of the series


def compare_routes(spec_a: str, spec_b: str) -> tuple[ModelChoice, ModelChoice]:
    """The two models of a comparison; ValueError (422) for a bad, free or repeated one."""
    from yomiflow.usecases.config import ConfigError

    choices: list[ModelChoice] = []
    for spec in (spec_a, spec_b):
        raw = spec.strip()
        if ":" not in raw or not raw.split(":", 1)[1].strip():
            raise coded(
                ValueError(f"model phải có dạng nhà cung cấp:model, không phải {spec!r}"),
                "compare_bad_model",
                model=spec,
            )
        try:
            choice = ModelChoice.parse(raw)
        except ConfigError as err:
            raise coded(ValueError(str(err)), "compare_bad_model", model=spec) from None
        if choice.model.endswith(":free"):
            raise _free_refused(ValueError, choice, "bước dịch")
        choices.append(choice)
    first, second = choices
    if first == second:
        raise coded(
            ValueError(f"hai bên phải là hai model khác nhau (cả hai đều là {first})"),
            "compare_same_model",
            model=str(first),
        )
    return first, second


# A comparison killed with the app (closed mid-run, power cut) leaves its scratch copy behind,
# a full copy of the database. A live run writes its copy every scene and waits at most a night
# for off-peak hours, so a copy untouched this long is such a leftover.
_STALE_SCRATCH_SECONDS = 2 * 86_400
_SCRATCH_DIR_PREFIX = "compare-"
_SCRATCH_NAME = f"copy{repo.SCRATCH_SUFFIX}"


def _sweep_stale_scratch(data_dir: Path) -> None:
    """Delete scratch copies left by a comparison that never reached its own cleanup."""
    now = time.time()
    for folder in data_dir.glob(f"{_SCRATCH_DIR_PREFIX}*"):
        try:
            entries = list(folder.iterdir()) if folder.is_dir() else None
            # Only our own folders: nothing in them but the copy and its -wal/-shm files.
            if entries is None or any(not e.name.startswith(_SCRATCH_NAME) for e in entries):
                continue
            newest = max(os.stat(x).st_mtime for x in (folder, *entries))
        except OSError:
            continue
        if now - newest > _STALE_SCRATCH_SECONDS:
            shutil.rmtree(folder, ignore_errors=True)


def _shuffled[T](pair: tuple[T, T]) -> tuple[T, T]:
    """The pair as is or swapped, by a coin the page cannot predict."""
    return pair if secrets.randbelow(2) == 0 else (pair[1], pair[0])


def _compare_translator(
    settings: Settings,
    volume_id: int,
    db_path: Path,
    choice: ModelChoice,
    budget: Budget,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> Translator:
    """One model alone: no chain and no refusal fallback, whose lines would put a third model
    into a side the reader judges as this one."""
    notice = RetryNotice(progress)
    runner = make_runner(
        choice, settings, volume_id, budget, notice, purpose_prefix=COMPARE_PURPOSE
    )
    eng = Translator(
        db_path,
        runner=runner,
        model=choice.model,
        family=model_family(choice.provider, choice.model, settings.providers),
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=settings.thinking,
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
        offpeak_only=settings.offpeak_only,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    eng.retry_notice = notice
    return eng


@_locked
def compare_models(
    settings: Settings,
    volume_id: int,
    spec_a: str,
    spec_b: str,
    *,
    progress: Callable[[int], Progress | None] | None = None,
    cancel: threading.Event | None = None,
) -> CompareRun:
    """Translate the sample chapter with two models and store both versions, unnamed.

    Each side runs the normal Phase 2 engine (same prompt, same notebook) on a scratch copy of
    the database whose sample chapter is reset to untranslated, so both start from the same
    state and nothing the reader has, hand edits included, is read as an answer or overwritten.
    Calls are recorded against the volume (``compare.*``) and share one budget from
    :func:`volume_budget`. ``progress(n)`` gives the reporter for the n-th translation (0, 1).
    """
    first, second = compare_routes(spec_a, spec_b)
    sample = sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    # Drawn here and stored with the run: the page learns the order only from a pick.
    sides = dict(zip(COMPARE_LABELS, _shuffled((first, second)), strict=True))
    # The sides also run in an order of their own: the live cost and progress of a run would
    # otherwise tell which side is the dearer model before the reader has judged.
    order = _shuffled(COMPARE_LABELS)
    texts: dict[CompareLabel, dict[int, str]] = {}
    stored: dict[str, dict[str, Any]] = {}
    _sweep_stale_scratch(settings.data_dir)
    # ignore_cleanup_errors: a copy Windows still holds open must not turn a finished comparison
    # into a failed one; the sweep above removes it on a later run.
    with tempfile.TemporaryDirectory(
        dir=settings.data_dir, prefix=_SCRATCH_DIR_PREFIX, ignore_cleanup_errors=True
    ) as tmp:
        scratch = Path(tmp) / _SCRATCH_NAME
        with open_db(settings.db_path) as conn:
            backup_db(conn, scratch)
        for n, label in enumerate(order):
            choice = sides[label]
            if cancel is not None and cancel.is_set():
                raise Cancelled
            with open_db(scratch) as conn:
                repo.reset_chapter_in_copy(conn, sample.chapter_id)
            eng = _compare_translator(
                settings,
                volume_id,
                scratch,
                choice,
                budget,
                progress(n) if progress is not None else None,
                cancel,
            )
            with open_db(settings.db_path) as conn:
                before = repo.volume_cost(conn, volume_id).cost_usd
            stats = eng.translate_volume(volume_id, chapter_ids=[sample.chapter_id])
            with open_db(settings.db_path) as conn:
                cost = repo.volume_cost(conn, volume_id).cost_usd - before
            with open_db(scratch) as conn:
                ids = [s.id for s in repo.list_segments(conn, chapter_id=sample.chapter_id)]
                texts[label] = {sid: t.text for sid, t in repo.get_translations(conn, ids).items()}
            stored[label] = CompareSide(
                model=str(choice), cost_usd=round(cost, 6), failed=stats.segments_failed
            ).model_dump()
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, chapter_id=sample.chapter_id)
        payload = {
            "chapter_id": sample.chapter_id,
            "chapter": sample.title,
            "sides": stored,
            "lines": [[s.id, texts["A"].get(s.id), texts["B"].get(s.id)] for s in segs],
        }
        with transaction(conn):
            run_id = repo.add_event(
                conn, volume_id=volume_id, kind=COMPARE_RUN_EVENT, payload=payload
            )
        return _compare_run(conn, repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT))


def _verdict(row: repo.EventRow) -> CompareVerdict:
    p = row.payload
    return CompareVerdict(
        run_id=int(p["ref"]),
        volume_id=row.volume_id or 0,
        chapter=str(p.get("chapter", "")),
        choice=p["choice"],
        winner=p.get("winner"),
        A=CompareSide(**p["A"]),
        B=CompareSide(**p["B"]),
        picked_at=row.created_at,
    )


def _compare_run(conn: sqlite3.Connection, row: repo.EventRow) -> CompareRun:
    p = row.payload
    chapter_id = int(p["chapter_id"])
    source = {s.id: s.plain_text for s in repo.list_segments(conn, chapter_id=chapter_id)}
    sides = p["sides"]
    pick = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=row.id)
    return CompareRun(
        run_id=row.id,
        volume_id=row.volume_id or 0,
        chapter_id=chapter_id,
        chapter=str(p["chapter"]),
        created_at=row.created_at,
        models=sorted(str(sides[k]["model"]) for k in COMPARE_LABELS),
        cost_usd=round(sum(float(sides[k]["cost_usd"]) for k in COMPARE_LABELS), 6),
        lines=[
            CompareLine(segment_id=sid, source=source.get(sid, ""), a=a, b=b)
            for sid, a, b in p["lines"]
        ],
        verdict=None if pick is None else _verdict(pick),
    )


def compare_state(settings: Settings, volume_id: int) -> CompareState:
    """The volume's latest comparison (blind until picked) and the series' latest verdict."""
    with open_db(settings.db_path) as conn:
        volume = repo.get_volume(conn, volume_id)
        row = repo.latest_event_row(conn, volume_id=volume_id, kind=COMPARE_RUN_EVENT)
        last = repo.latest_series_event(conn, series_id=volume.series_id, kind=COMPARE_PICK_EVENT)
        return CompareState(
            run=None if row is None else _compare_run(conn, row),
            series_last=None if last is None else _verdict(last),
        )


def pick_compare(
    settings: Settings, volume_id: int, run_id: int, choice: CompareChoice
) -> CompareVerdict:
    """Record the reader's pick as an event, then reveal both sides. The first pick of a run
    stands: asking again (a double click, a second window) returns it unchanged."""
    with open_db(settings.db_path) as conn, transaction(conn):
        row = repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT)
        if row.volume_id != volume_id:
            raise NotFoundError(f"lượt so sánh {run_id}")
        done = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=run_id)
        if done is None:
            sides = row.payload["sides"]
            pick_id = repo.add_event(
                conn,
                volume_id=volume_id,
                kind=COMPARE_PICK_EVENT,
                payload={
                    "ref": run_id,
                    "choice": choice,
                    "winner": None if choice == "same" else sides[choice]["model"],
                    "chapter": row.payload["chapter"],
                    "A": sides["A"],
                    "B": sides["B"],
                },
            )
            done = repo.get_event(conn, pick_id, kind=COMPARE_PICK_EVENT)
        return _verdict(done)
