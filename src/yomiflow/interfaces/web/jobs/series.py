"""The job that translates a whole series, volume after volume (ADR-0021)."""

from __future__ import annotations

import threading
from collections.abc import Collection

from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    ConnectionLostError,
    LLMError,
    NetworkDownError,
    RateLimitError,
    llm_error_code,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.jobs.manager import (
    SERIES_AUTO,
    SERIES_QUEUE,
    JobFn,
    JobManager,
    MoveTo,
    Outcome,
    Progress,
    error_data,
    resumable,
)
from yomiflow.shared.errors import Cancelled, coded
from yomiflow.usecases import pipeline, planning, services
from yomiflow.usecases.config import Settings

# Share of one volume's slot on the series progress bar taken by reading ahead.
_PRESCAN_SHARE = 0.2


def series_queue_fn(
    settings: Settings,
    series_id: int,
    todo: list[repo.VolumeRow],
    budget_usd: float | None,
    move: MoveTo,
    mode: planning.RunMode = "pipeline",
    *,
    export_only: Collection[int] = (),
) -> JobFn:
    """The app's "translate whole series": :func:`services.run_series_queue` without
    auto-approve (the stop for notebook review is the point) in pipeline mode, or
    :func:`pipeline.run_auto_queue` (notebook approved, AI review and redo) in automatic mode
    (ADR-0025). Its row follows the volume it is on, its progress spreads over the volumes it
    had left when it started."""
    completed = services.QueueResult()
    slot = {v.id: i for i, v in enumerate(todo)}
    width = 1.0 / max(1, len(todo))

    def run(progress: Progress, cancel: threading.Event) -> Outcome:
        span = [0.0, width]  # [start, width] of the step that runs now
        step_label = [""]  # pipeline series wrap raw engine lines as "1/5 Đọc trước: …"

        def on_step(vid: int, step: services.QueueStep) -> None:
            move(vid)
            start = slot.get(vid, 0) * width
            if step == "auto":
                span[:] = [start, width]
            elif step == "prescan":
                span[:] = [start, width * _PRESCAN_SHARE]
            else:
                span[:] = [start + width * _PRESCAN_SHARE, width * (1 - _PRESCAN_SHARE)]
            if mode == "auto":
                step_label[0] = ""
                progress(span[0], "bắt đầu")
            else:
                step_label[0] = (
                    f"1/5 {pipeline.LABELS['prescan']}"
                    if step == "prescan"
                    else f"2/5 {pipeline.LABELS['translate']}"
                )
                progress(span[0], f"{step_label[0]}: bắt đầu")

        def step_progress(frac: float, message: str) -> None:
            framed = f"{step_label[0]}: {message}" if step_label[0] else message
            progress(span[0] + span[1] * min(max(frac, 0.0), 1.0), framed)

        # Only what the manager holds: a volume imported since the start is held by no one.
        held = set(slot).difference(completed.translated)
        if mode == "auto":
            res = pipeline.run_auto_queue(
                settings,
                series_id,
                progress=step_progress,
                cancel=cancel,
                series_budget_usd=budget_usd,
                on_step=on_step,
                only=held,
                export_only=export_only,
            )
        else:
            res = services.run_series_queue(
                settings,
                series_id,
                progress=step_progress,
                cancel=cancel,
                series_budget_usd=budget_usd,
                on_step=on_step,
                only=held,
            )
        # A new queue invocation reports only books completed since its last interruption.
        res.translated[:0] = completed.translated
        res.to_check[:0] = completed.to_check
        res.open_issues += completed.open_issues
        res.missing += completed.missing
        done = len(res.translated)
        at = res.waiting_for if res.waiting_for is not None else res.failed
        if at is None:
            if res.to_check:
                return Outcome(
                    "queue_auto_done_check",
                    f"tự động xong cả bộ: {done} tập, {len(res.to_check)} sách cần xem lại",
                    {
                        "translated": done,
                        "open": res.open_issues,
                        "failed": res.missing,
                        "books": len(res.to_check),
                    },
                )
            if res.missing:
                left = f"còn {res.missing} đoạn chưa dịch được"
                if mode == "auto":
                    return Outcome(
                        "queue_auto_done_missing",
                        f"tự động xong cả bộ: {done} tập, {left}",
                        {"translated": done, "open": res.open_issues, "failed": res.missing},
                    )
                return Outcome(
                    "queue_done_missing",
                    f"xong cả bộ: dịch {done} tập, {left}",
                    {"translated": done, "failed": res.missing},
                )
            if mode == "auto":
                return Outcome(
                    "queue_auto_done",
                    f"tự động xong cả bộ: {done} tập, còn {res.open_issues} chỗ cần xem",
                    {"translated": done, "open": res.open_issues},
                )
            return Outcome("queue_done", f"xong cả bộ: dịch {done} tập", {"translated": done})
        move(at)
        with open_db(settings.db_path) as conn:
            vol = repo.get_volume(conn, at)
        where: dict[str, int | str] = {
            "volume_id": vol.id,
            "ordinal": vol.ordinal,
            "title": vol.title,
            "translated": done,
        }
        name = f"tập {vol.ordinal} “{vol.title}”"
        if res.waiting_for is not None:
            return Outcome(
                "queue_review",
                f"chờ duyệt sổ tay của {name}: duyệt xong bấm dịch cả bộ lại",
                where,
            )
        cause = res.cause
        if isinstance(
            cause,
            Cancelled
            | ConnectionLostError
            | NetworkDownError
            | QuotaExhaustedError
            | RateLimitError,
        ):
            completed.translated = res.translated
            completed.to_check = res.to_check
            completed.open_issues = res.open_issues
            completed.missing = res.missing
            raise cause
        if cause is None:  # lines failed: a rerun retries only those
            data = {**where, "failed": res.segments_failed, "detail": res.error}
            return Outcome(
                "queue_failed_lines",
                f"dừng ở {name}: {res.error}",
                data,
                status="failed",
            )
        data = {**error_data(cause, res.error), **where}
        if isinstance(cause, BudgetExceededError):
            return Outcome("queue_budget", f"dừng ở {name}: {res.error}", data, status="failed")
        if isinstance(cause, LLMError) and "error_code" not in data:
            data.update(error_code=llm_error_code(cause), reason=res.error)
        return Outcome("queue_failed", f"dừng ở {name}: {res.error}", data, status="failed")

    return resumable(run)


def start_series_queue(
    manager: JobManager,
    settings: Settings,
    series_id: int,
    budget_usd: float | None,
    mode: planning.RunMode = "pipeline",
    *,
    told_free: bool = False,
    asked: Collection[int] | None = None,
) -> tuple[int, bool]:
    """Start (or return the running) queue of a series → ``(job id, created)``.

    NotFoundError for an unknown series; StoreError (409) when the series has no volume left
    or one of its volumes already runs a job; ModelNotReadyError when a model it needs has no
    key yet. Automatic mode also needs the review model and the volume's notebook approval is
    given by the run itself (ADR-0025). ``told_free``: the reader was asked about writing EPUBs
    only, so a volume that needs a model by now is refused (``export_only_changed``).
    ``asked``: the volumes the cost was given for; one more is refused (``queue_changed``)."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
    if not volumes:
        raise coded(StoreError("bộ truyện này không còn tập nào"), "series_empty")
    running = manager.running_series(series_id)
    if running is not None:
        return running, False
    todo = services.queue_volumes(settings, series_id, mode=mode)
    book_only = planning.without_models(settings, [v.id for v in todo], mode=mode)
    paid = [v.id for v in todo if v.id not in book_only]
    if asked is not None and any(v.id not in asked for v in todo):
        raise coded(
            StoreError("bộ truyện vừa có thêm tập cần làm: hãy bấm lại để xem chi phí"),
            "queue_changed",
        )
    if told_free and paid:
        raise services.export_only_changed()
    services.require_ready(settings, planning.queue_stages(settings, paid))
    if mode == "auto" and paid:
        services.require_review_ready(settings)
    first = (todo or volumes)[0].id
    return manager.start_series(
        series_id,
        [v.id for v in volumes],
        first,
        lambda move: series_queue_fn(
            settings, series_id, todo, budget_usd, move, mode, export_only=book_only
        ),
        kind=SERIES_AUTO if mode == "auto" else SERIES_QUEUE,
    )
