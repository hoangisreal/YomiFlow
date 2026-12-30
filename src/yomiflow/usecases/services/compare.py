"""Blind comparison of two to six models on one sample chapter (ADR-0020)."""

from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from itertools import zip_longest
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel

from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.base import model_family
from yomiflow.infra.llm.errors import LLMError, ProviderError
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import backup_db, open_db, transaction
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.shared.errors import Cancelled, coded
from yomiflow.usecases.config import ModelChoice, Settings, spare_effort
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    volume_budget,
)

logger = logging.getLogger(__name__)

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
        for _id, chapter, text in repo.segment_texts(conn, volume_id):
            texts.setdefault(chapter, []).append(text)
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


# ADR-0020: the sample chapter is translated by each model in a scratch copy of the database, and
# shown as A, B, C… in an order drawn here; which model wrote which side is told only once the
# reader has picked. The volume's own translations are never touched.
COMPARE_RUN_EVENT = "compare.run"
COMPARE_PICK_EVENT = "compare.pick"
# llm_call.purpose prefix: a comparison's cost is counted apart from the volume's translation.
COMPARE_PURPOSE = "compare."
CompareLabel = Literal["A", "B", "C", "D", "E", "F"]
CompareChoice = Literal["A", "B", "C", "D", "E", "F", "same"]
COMPARE_LABELS: tuple[CompareLabel, ...] = ("A", "B", "C", "D", "E", "F")
COMPARE_MIN = 2


class CompareRoute(NamedTuple):
    choice: ModelChoice
    effort: Thinking


class CompareSide(BaseModel):
    label: CompareLabel
    model: str  # provider:model
    effort: Thinking | None = None  # as asked for (None: compared before it was stored)
    cost_usd: float  # what this side's translation cost (0 when served from the cache)
    failed: int  # lines the model gave no usable text for
    seconds: float | None = None  # how long it took (None: compared before 0.3.2)
    picks: int = 0  # passages the reader liked best in this side


class CompareDropout(BaseModel):
    """A model that could not finish the chapter: named at once, it is not one of the sides."""

    model: str
    effort: Thinking | None = None
    reason: str


class CompareLine(BaseModel):
    segment_id: int
    source: str  # the original line as plain text (placeholder tags stay in ``texts``)
    texts: list[str | None]  # one per label of the run; None: no usable line from that model


class CompareVerdict(BaseModel):
    """The reader's pick and, now that it is made, which model wrote each side."""

    run_id: int
    volume_id: int
    chapter: str
    choice: CompareChoice
    winner: str | None  # model of the side picked; None for "about the same"
    winner_effort: Thinking | None = None
    sides: list[CompareSide]
    picked_at: str


class CompareRun(BaseModel):
    """One finished comparison. Until ``verdict`` is set nothing here says which model is which:
    ``models`` (``efforts`` beside it) is sorted by name and the per-side cost (a hint at the
    model) is held back."""

    run_id: int
    volume_id: int
    chapter_id: int
    chapter: str
    created_at: str
    labels: list[CompareLabel]
    models: list[str]
    efforts: list[Thinking | None]
    dropouts: list[CompareDropout]
    cost_usd: float  # every side together
    lines: list[CompareLine]
    verdict: CompareVerdict | None


class CompareState(BaseModel):
    run: CompareRun | None  # the volume's latest comparison
    series_last: CompareVerdict | None  # the latest pick on any volume of the series


def compare_routes(
    settings: Settings, specs: Sequence[str], efforts: Sequence[Thinking | None] = ()
) -> list[CompareRoute]:
    """The sides of a comparison, ``efforts`` in the order of ``specs`` (missing or None: the
    level that model would translate at, which may be the one of another side).

    ValueError (422) for a bad or free model, one named twice at the same effort, or for fewer
    than two or more than six."""
    from yomiflow.usecases.config import ConfigError

    if not COMPARE_MIN <= len(specs) <= len(COMPARE_LABELS):
        raise coded(
            ValueError(f"so sánh cần từ {COMPARE_MIN} đến {len(COMPARE_LABELS)} model"),
            "compare_model_count",
            low=COMPARE_MIN,
            high=len(COMPARE_LABELS),
        )
    if len(efforts) > len(specs):
        raise ValueError("có nhiều mức suy luận hơn số model")
    routes: list[CompareRoute] = []
    for spec, effort in zip_longest(specs, efforts):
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
        route = CompareRoute(choice, effort or spare_effort(settings, choice))
        if route in routes:
            raise coded(
                ValueError(f"mỗi model và mức suy luận chỉ chọn một lần ({choice} bị trùng)"),
                "compare_same_model",
                model=str(choice),
            )
        routes.append(route)
    return routes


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


def _shuffled[T](items: Sequence[T]) -> list[T]:
    """The items in an order the page cannot predict."""
    out = list(items)
    for i in range(len(out) - 1, 0, -1):
        j = i - secrets.randbelow(i + 1)
        out[i], out[j] = out[j], out[i]
    return out


def _compare_translator(
    settings: Settings,
    volume_id: int,
    db_path: Path,
    choice: ModelChoice,
    effort: Thinking,
    budget: Budget,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> Translator:
    """One model alone: no chain and no refusal fallback, whose lines would put a third model
    into a side the reader judges as this one."""
    notice = RetryNotice(progress)
    runner = make_runner(
        choice, settings, volume_id, budget, notice, cancel=cancel, purpose_prefix=COMPARE_PURPOSE
    )
    eng = Translator(
        db_path,
        runner=runner,
        model=choice.model,
        family=model_family(choice.provider, choice.model, settings.providers),
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=effort,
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
    specs: Sequence[str],
    *,
    efforts: Sequence[Thinking | None] = (),
    progress: Callable[[int], Progress | None] | None = None,
    cancel: threading.Event | None = None,
) -> CompareRun:
    """Translate the sample chapter with each model (at its effort) and store the versions, unnamed.

    Each side runs the normal Phase 2 engine (same prompt, same notebook) on a scratch copy of
    the database whose sample chapter is reset to untranslated, so all start from the same
    state and nothing the reader has, hand edits included, is read as an answer or overwritten.
    Calls are recorded against the volume (``compare.*``) and share one budget from
    :func:`volume_budget`. ``progress(n)`` gives the reporter for the n-th translation (from 0).

    A model that stops for good drops out with its reason, and the budget running out drops
    those still to come: what the others wrote is paid for. Fewer than two left is an error.
    """
    routes = compare_routes(settings, specs, efforts)
    sample = sample_chapter(settings, volume_id)
    with open_db(settings.db_path) as conn:
        budget = volume_budget(conn, settings, volume_id)
    texts: dict[CompareRoute, dict[int, str]] = {}
    made: dict[CompareRoute, dict[str, Any]] = {}
    dropouts: list[CompareDropout] = []
    last_error: Exception | None = None
    _sweep_stale_scratch(settings.data_dir)
    # ignore_cleanup_errors: a copy Windows still holds open must not turn a finished comparison
    # into a failed one; the sweep above removes it on a later run.
    with tempfile.TemporaryDirectory(
        dir=settings.data_dir, prefix=_SCRATCH_DIR_PREFIX, ignore_cleanup_errors=True
    ) as tmp:
        scratch = Path(tmp) / _SCRATCH_NAME
        with open_db(settings.db_path) as conn:
            backup_db(conn, scratch)
        # The sides run in an order of their own: the live cost and progress of a run would
        # otherwise tell which side is the dearer model before the reader has judged.
        for n, route in enumerate(_shuffled(routes)):
            choice, effort = route
            if cancel is not None and cancel.is_set():
                raise Cancelled
            if len(routes) - len(dropouts) < COMPARE_MIN:
                break  # nothing to compare any more: do not pay for the rest
            with open_db(scratch) as conn:
                repo.reset_chapter_in_copy(conn, sample.chapter_id)
            with open_db(settings.db_path) as conn:
                before = repo.volume_cost(conn, volume_id).cost_usd
            began = time.monotonic()
            try:
                eng = _compare_translator(
                    settings,
                    volume_id,
                    scratch,
                    choice,
                    effort,
                    budget,
                    progress(n) if progress is not None else None,
                    cancel,
                )
                stats = eng.translate_volume(volume_id, chapter_ids=[sample.chapter_id])
            except LLMError as exc:
                logger.warning("so sánh: %s bỏ cuộc: %s", choice, exc)
                last_error = exc
                reason = redact(str(exc))[:300]
                dropouts.append(CompareDropout(model=str(choice), effort=effort, reason=reason))
                continue
            if not stats.segments_written + stats.segments_cached:
                last_error = ProviderError(f"{choice} không dịch được dòng nào")
                reason = str(last_error)
                dropouts.append(CompareDropout(model=str(choice), effort=effort, reason=reason))
                continue
            seconds = time.monotonic() - began
            with open_db(settings.db_path) as conn:
                cost = repo.volume_cost(conn, volume_id).cost_usd - before
            with open_db(scratch) as conn:
                ids = [s.id for s in repo.list_segments(conn, chapter_id=sample.chapter_id)]
                texts[route] = {sid: t.text for sid, t in repo.get_translations(conn, ids).items()}
            made[route] = {
                "model": str(choice),
                "effort": effort,
                "cost_usd": round(cost, 6),
                "failed": stats.segments_failed,
                "seconds": round(seconds, 1),
            }
    if len(made) < COMPARE_MIN:
        assert last_error is not None  # every model either wrote the chapter or dropped out
        raise last_error
    # Drawn here and stored with the run: the page learns the order only from a pick.
    drawn = _shuffled([r for r in routes if r in made])
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, chapter_id=sample.chapter_id)
        payload = {
            "chapter_id": sample.chapter_id,
            "chapter": sample.title,
            "sides": {
                label: made[side] for label, side in zip(COMPARE_LABELS, drawn, strict=False)
            },
            "dropouts": [d.model_dump() for d in dropouts],
            "lines": [[s.id, *(texts[side].get(s.id) for side in drawn)] for s in segs],
        }
        with transaction(conn):
            run_id = repo.add_event(
                conn, volume_id=volume_id, kind=COMPARE_RUN_EVENT, payload=payload
            )
        return _compare_run(conn, repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT))


def _sides(stored: Mapping[str, Any], picks: Mapping[str, int] | None = None) -> list[CompareSide]:
    return [
        CompareSide(**{**stored[k], "label": k, "picks": (picks or {}).get(k, 0)})
        for k in COMPARE_LABELS
        if k in stored
    ]


def _verdict(row: repo.EventRow) -> CompareVerdict:
    p = row.payload
    return CompareVerdict(
        run_id=int(p["ref"]),
        volume_id=row.volume_id or 0,
        chapter=str(p.get("chapter", "")),
        choice=p["choice"],
        winner=p.get("winner"),
        winner_effort=p.get("winner_effort"),
        # Before 0.3.2 the two sides were stored under their own names.
        sides=_sides(p.get("sides") or p, p.get("picks")),
        picked_at=row.created_at,
    )


def _compare_run(conn: sqlite3.Connection, row: repo.EventRow) -> CompareRun:
    p = row.payload
    chapter_id = int(p["chapter_id"])
    source = {s.id: s.plain_text for s in repo.list_segments(conn, chapter_id=chapter_id)}
    sides = _sides(p["sides"])
    by_name = sorted(sides, key=lambda s: (s.model, s.effort or ""))
    pick = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=row.id)
    return CompareRun(
        run_id=row.id,
        volume_id=row.volume_id or 0,
        chapter_id=chapter_id,
        chapter=str(p["chapter"]),
        created_at=row.created_at,
        labels=[s.label for s in sides],
        models=[s.model for s in by_name],
        efforts=[s.effort for s in by_name],
        dropouts=[CompareDropout(**d) for d in p.get("dropouts", [])],
        cost_usd=round(sum(s.cost_usd for s in sides), 6),
        lines=[
            CompareLine(segment_id=sid, source=source.get(sid, ""), texts=texts)
            for sid, *texts in p["lines"]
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
    settings: Settings,
    volume_id: int,
    run_id: int,
    choice: CompareChoice,
    line_picks: Mapping[int, CompareLabel] | None = None,
) -> CompareVerdict:
    """Record the reader's pick as an event, then reveal every side. The first pick of a run
    stands: asking again (a double click, a second window) returns it unchanged.

    ``line_picks`` is the side liked best per passage, counted into each side's ``picks``."""
    with open_db(settings.db_path) as conn, transaction(conn):
        row = repo.get_event(conn, run_id, kind=COMPARE_RUN_EVENT)
        if row.volume_id != volume_id:
            raise NotFoundError(f"lượt so sánh {run_id}")
        done = repo.event_answering(conn, kind=COMPARE_PICK_EVENT, event_id=run_id)
        if done is None:
            sides = row.payload["sides"]
            lines = {line[0] for line in row.payload["lines"]}
            chosen = {k: v for k, v in (line_picks or {}).items() if k in lines}
            for label in (choice, *chosen.values()):
                if label != "same" and label not in sides:
                    raise coded(
                        ValueError(f"lượt so sánh này không có bản {label}"),
                        "compare_bad_choice",
                        side=label,
                    )
            pick_id = repo.add_event(
                conn,
                volume_id=volume_id,
                kind=COMPARE_PICK_EVENT,
                payload={
                    "ref": run_id,
                    "choice": choice,
                    "winner": None if choice == "same" else sides[choice]["model"],
                    "winner_effort": None if choice == "same" else sides[choice].get("effort"),
                    "chapter": row.payload["chapter"],
                    "sides": sides,
                    "picks": dict(Counter(chosen.values())),
                },
            )
            done = repo.get_event(conn, pick_id, kind=COMPARE_PICK_EVENT)
        return _verdict(done)
