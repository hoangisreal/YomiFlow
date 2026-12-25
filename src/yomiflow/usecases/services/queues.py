"""Several volumes in order, one after the other, under one budget (ADR-0021)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Collection
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.engines.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import BudgetExceededError, LLMError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.exports import export_current
from yomiflow.usecases.services.phase1 import approve_bible, prescan, prescan_map_failures
from yomiflow.usecases.services.review import auto_cycle_current
from yomiflow.usecases.services.runners import Progress
from yomiflow.usecases.services.translation import too_many_failed, translate


class QueueResult(BaseModel):
    translated: list[int] = Field(default_factory=list)  # volumes whose Phase 2 completed now
    waiting_for: int | None = None  # the volume whose bible needs your review
    failed: int | None = None  # the volume where a run stopped with an error
    error: str = ""
    # When ``failed`` stopped on failed lines (no ``cause`` then); for the app's series job,
    # not serialized so the CLI's --json stays as it was.
    segments_failed: int = Field(default=0, exclude=True)
    # Findings left open after an automatic-mode run; app-only, like segments_failed.
    open_issues: int = Field(default=0, exclude=True)
    # Lines left in the original in the volumes that went through all the same; app-only too.
    missing: int = Field(default=0, exclude=True)
    # Volumes whose new book has a warning of its own, seen in their Export section; app-only.
    to_check: list[int] = Field(default_factory=list, exclude=True)
    # The exception behind ``failed``, so the CLI can give it its own exit code (budget,
    # quota, key); not serialized.
    cause: Exception | None = Field(default=None, exclude=True)

    model_config = {"arbitrary_types_allowed": True}


def run_queue(
    settings: Settings,
    series_name: str,
    *,
    auto_approve: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
) -> QueueResult:
    """Translate a series volume by volume: Phase 1, then your review, then Phase 2.

    Volumes go in order because each one's bible builds on the previous ones. The queue stops
    at the first volume whose bible is not approved (rerun after ``approve``), so it can run
    overnight up to that gate; ``auto_approve`` is for runs where you accept the bible as is.
    Everything resumes from checkpoints, and finished volumes cost nothing.

    ``series_budget_usd`` caps what the whole series may have cost (every run, removed volumes
    included): each volume may spend what is left of it, never more than its own cap.
    """
    with open_db(settings.db_path) as conn:
        # Typed by a person: case and composed/decomposed letters must not matter (exact wins).
        series = repo.find_series(conn, series_name)
        if series is None:
            raise coded(
                StoreError(f"không có bộ truyện tên {series_name!r}"),
                "series_unknown",
                name=series_name,
            )
    return run_series_queue(
        settings,
        series.id,
        auto_approve=auto_approve,
        progress=progress,
        cancel=cancel,
        series_budget_usd=series_budget_usd,
    )


QueueStep = Literal["prescan", "translate", "auto"]
QueueMode = Literal["pipeline", "auto"]


def queue_volumes(
    settings: Settings, series_id: int, *, mode: QueueMode = "pipeline"
) -> list[repo.VolumeRow]:
    """The series' active volumes the queue still has work on, in order (404: no series).

    In automatic mode a translated volume without a current automatic review still has work
    (ADR-0025): the reader can finish a series started in pipeline mode with the AI review on.
    """
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
        return [v for v in volumes if not _queue_finished(conn, settings, v, mode=mode)]


def queue_finished(settings: Settings, volume_id: int, *, mode: QueueMode) -> bool:
    """Asked again when the queue reaches the volume: the reader may have finished it meanwhile."""
    with open_db(settings.db_path) as conn:
        return _queue_finished(conn, settings, repo.get_volume(conn, volume_id), mode=mode)


def _queue_finished(
    conn: sqlite3.Connection,
    settings: Settings,
    vol: repo.VolumeRow,
    *,
    mode: QueueMode = "pipeline",
) -> bool:
    if not _translated(conn, settings, vol):
        return False
    if mode != "auto":
        return True
    # The run ends with the book: one that stopped before writing it still has that to do.
    return auto_cycle_current(settings, vol.id) and export_current(conn, settings, vol.id)


def _translated(conn: sqlite3.Connection, settings: Settings, vol: repo.VolumeRow) -> bool:
    dry = settings.translate.provider == repo.DRY_RUN_MODEL
    # A --dry-run marks a volume translated and read ahead with echo: not done for real.
    return vol.status == "translated" and (dry or not repo.has_dry_run(conn, vol.id))


def only_export_left(settings: Settings, volume_id: int) -> bool:
    """An automatic run got through its review and stopped before the book was written: going
    through the paid steps again would edit, and charge for, what is finished."""
    with open_db(settings.db_path) as conn:
        exported = export_current(conn, settings, volume_id)
    return not exported and models_done(settings, volume_id)


def models_done(settings: Settings, volume_id: int) -> bool:
    """Nothing in the volume waits for a model: translated, and reviewed by the automatic mode."""
    with open_db(settings.db_path) as conn:
        done = _translated(conn, settings, repo.get_volume(conn, volume_id))
    return done and auto_cycle_current(settings, volume_id)


def export_only_changed() -> StoreError:
    """The reader was told that only the EPUB is left, at no cost, and that is no longer so."""
    return coded(
        StoreError(
            "tập vừa có thay đổi nên lại cần model, không chỉ còn xuất EPUB: hãy bấm lại để "
            "xem chi phí"
        ),
        "export_only_changed",
    )


def run_series_queue(
    settings: Settings,
    series_id: int,
    *,
    auto_approve: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
    on_step: Callable[[int, QueueStep], None] | None = None,
    only: Collection[int] | None = None,
) -> QueueResult:
    """:func:`run_queue` by series id; ``on_step(volume_id, step)`` is told before each paid
    step, so the app's series job can follow the volume it is on (ADR-0021). ``only``: the
    volumes the app's job holds; one imported after it started is not its to translate."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
    if only is not None:
        volumes = [v for v in volumes if v.id in only]
    result = QueueResult()
    for vol in volumes:
        with open_db(settings.db_path) as conn:
            vol = repo.get_volume(conn, vol.id)
            dry = settings.translate.provider == repo.DRY_RUN_MODEL
            finished = _queue_finished(conn, settings, vol)
            have_bible = repo.prescan_done(conn, vol.id, dry_run=dry) is not None
        if finished:
            continue
        try:
            run = within_series_budget(settings, series_id, vol.id, series_budget_usd)
            # The one-button run's rule: a chapter whose map failed is read again (only it is
            # paid), and a notebook that still misses chapters is not translated with.
            if not have_bible or prescan_map_failures(settings, vol.id):
                if on_step is not None:
                    on_step(vol.id, "prescan")
                prescan(run, vol.id, progress=progress, cancel=cancel)
                if failed_maps := prescan_map_failures(settings, vol.id):
                    chapters = ", ".join(map(str, failed_maps))
                    raise coded(
                        StoreError(
                            f"đọc trước lỗi ở chương {chapters}; chạy lại queue để thử lại các "
                            "chương đó"
                        ),
                        "prescan_failed",
                        chapters=chapters,
                    )
            with open_db(settings.db_path) as conn:
                # After reading ahead: a notebook that just changed waits for a new review.
                approved = repo.bible_approved(conn, vol.id)
            if not approved:
                if not auto_approve:
                    result.waiting_for = vol.id
                    return result
                approve_bible(run, vol.id, confirm_edges=False)
            if on_step is not None:
                on_step(vol.id, "translate")
            stats = translate(run, vol.id, progress=progress, cancel=cancel)
        except (LLMError, StoreError, PrescanCancelled, Cancelled) as exc:
            error = str(exc)
            if isinstance(exc, NotFoundError):
                error = f"không tìm thấy {error}"  # the error names only what was missing
            result.failed, result.error = vol.id, error  # cause keeps the kind
            result.cause = exc
            return result
        if not too_many_failed(run, vol.id, stats.segments_failed):
            result.translated.append(vol.id)
            result.missing += stats.segments_failed
        else:
            result.failed = vol.id
            result.segments_failed = stats.segments_failed
            result.error = f"{stats.segments_failed} đoạn bị lỗi; chạy lại queue để thử lại"
            return result
    return result


def within_series_budget(
    settings: Settings, series_id: int, volume_id: int, cap_usd: float | None
) -> Settings:
    """Settings whose volume cap leaves the series inside ``cap_usd`` (unchanged without one)."""
    if cap_usd is None:
        return settings
    with open_db(settings.db_path) as conn:
        left = cap_usd - repo.series_cost(conn, series_id)
        here = repo.volume_cost(conn, volume_id).cost_usd
    if left <= 0:
        raise coded(
            BudgetExceededError(
                f"đã tiêu hết ngân sách cả bộ (--series-budget {cap_usd:.2f} USD); nâng mức "
                "rồi chạy lại hàng đợi"
            ),
            "series_budget_exceeded",
            limit=f"{cap_usd:.2f}",
        )
    cap = here + left if settings.budget_usd is None else min(settings.budget_usd, here + left)
    return settings.model_copy(update={"budget_usd": cap})
