"""Background jobs for API v1: one thread per job, progress + stop via the DB;
:class:`JobWatcher` turns job rows into SSE events."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, get_args

from pydantic import BaseModel

from yomiflow.engines.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.engines.translate.engine import Cancelled
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    LLMError,
    NetworkDownError,
    llm_error_code,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db, transaction
from yomiflow.infra.store.errors import DiskFullError, StoreError, disk_full_named, is_disk_full
from yomiflow.infra.system import filelock
from yomiflow.infra.system.awake import keep_awake
from yomiflow.shared.errors import Params, code_of, coded
from yomiflow.usecases import pipeline, services
from yomiflow.usecases.config import Settings

logger = logging.getLogger(__name__)

STOP_POLL_S = 1.0  # how often a running job looks for a stop asked in another window
SWEEP_EVERY_S = 2.0  # how often an open window looks for jobs whose process is gone
# The last write of a job is retried this long (the user frees disk space), then given up.
SAVE_RETRY_S = 1.0
SAVE_RETRY_MAX_S = 15.0
SAVE_FOR_S = 600.0

Progress = Callable[[float, str], None]


@dataclass(frozen=True)
class Outcome:
    """How a job ended: a stable ``code`` + numbers for the app (it translates them), and the
    Vietnamese ``message`` the CLI and older clients show."""

    code: str
    message: str
    data: dict[str, int | str] = field(default_factory=dict)
    # A series queue reports a volume that failed or hit the budget as an outcome of its own
    # (it names the volume), yet the job must read as failed, not done.
    status: Literal["done", "failed"] = "done"


def _error_data(exc: BaseException, detail: str) -> Params:
    """A failed job's ``outcome_data``: the Vietnamese ``detail`` plus, when the error has one,
    its stable code and params so the app can say it in its own language (ADR-0011)."""
    data: Params = {"detail": detail}
    found = code_of(exc)
    if found is not None:
        code, params = found
        data.update(params)
        data["error_code"] = code
    return data


JobFn = Callable[[Progress, threading.Event], Outcome]
JobKind = Literal[
    "prescan",
    "translate",
    "scene",
    "bible-retranslate",
    "qa",
    "pronoun-fix",
    "refine",
    "auto-review",  # editor refine + bounded Auto-Resolve + consistency + audit (ADR-0023)
    "resolve-issues",  # bounded Auto-Resolve over open QA issues (ADR-0023)
    "segments",
    "pipeline",
    "sample",  # a trial: read ahead, translate the first real chapter, check it
    "reference-learn",  # names, terms and address words from the user's translation (ADR-0017)
    "compare",  # the sample chapter by two models, judged blind (ADR-0020)
]
JOB_KINDS: frozenset[str] = frozenset(get_args(JobKind))


class UnknownJobError(ValueError):
    """Not a job kind, or a kind missing what it needs (``scene`` without a scene id)."""


@dataclass(frozen=True)
class LineSelection:
    """What a ``segments`` job redoes: picked lines and/or every line with an open QA code."""

    segment_ids: tuple[int, ...] = ()
    issue_code: str | None = None
    note: str = ""  # why the lines are redone, sent to the model ("" = their QA findings)

    def empty(self) -> bool:
        return not self.segment_ids and not self.issue_code


@dataclass(frozen=True)
class CompareSpec:
    """The two models (``provider:model``) a ``compare`` job translates the sample with."""

    route_a: str
    route_b: str
    budget_usd: float | None = None  # this run's cap on top of the volume's own


def job_fn(
    settings: Settings,
    vid: int,
    kind: str,
    *,
    scene_id: int | None = None,
    chars: str = "",
    lines: LineSelection | None = None,
    review_characters: bool = False,
    compare: CompareSpec | None = None,
) -> JobFn:
    """The work behind a job kind, for ``/api/v1`` (serve, sidecar)."""
    if (
        kind not in JOB_KINDS
        or (kind == "scene" and scene_id is None)
        or (kind == "segments" and (lines is None or lines.empty()))
        or (kind == "compare" and compare is None)
    ):
        raise UnknownJobError(f"loại việc không hợp lệ: {kind}")

    def run(progress: Progress, cancel: threading.Event) -> Outcome:
        if kind == "prescan":
            b = services.prescan(settings, vid, progress=progress, cancel=cancel)
            failed = services.prescan_map_failures(settings, vid)
            warn = f"; map lỗi ở chương {failed}, chạy lại Pha 1 để thử lại" if failed else ""
            counts: dict[str, int | str] = {"characters": len(b.characters), "edges": len(b.edges)}
            if failed:
                counts["chapters"] = ", ".join(map(str, failed))
            return Outcome(
                "prescan_partial" if failed else "prescan",
                f"bible: {len(b.characters)} nhân vật, {len(b.edges)} cạnh{warn}",
                counts,
            )
        if kind == "translate":
            st = services.translate(settings, vid, progress=progress, cancel=cancel)
            return Outcome(
                "translate",
                f"dịch {st.segments_written}, cache {st.segments_cached}, lỗi {st.segments_failed}",
                {
                    "written": st.segments_written,
                    "cached": st.segments_cached,
                    "failed": st.segments_failed,
                },
            )
        if kind == "scene" and scene_id is not None:
            st = services.retranslate_scene(settings, scene_id, progress=progress, cancel=cancel)
            return Outcome(
                "scene",
                f"dịch lại cảnh: {st.segments_written} đoạn, lỗi {st.segments_failed}",
                {"written": st.segments_written, "failed": st.segments_failed},
            )
        if kind == "bible-retranslate":
            ids = {c for c in chars.split(",") if c}
            rb = services.retranslate_for_bible(
                settings, vid, ids, progress=progress, cancel=cancel
            )
            return Outcome(
                "bible_retranslate",
                f"dịch lại {rb.scenes} cảnh bị ảnh hưởng, lỗi {rb.segments_failed} đoạn",
                {"scenes": rb.scenes, "failed": rb.segments_failed},
            )
        if kind == "pronoun-fix":
            st = services.fix_pronouns(settings, vid, progress=progress, cancel=cancel)
            return Outcome(
                "pronoun_fix",
                f"sửa xưng hô: {st.segments_written} đoạn, lỗi {st.segments_failed}",
                {"written": st.segments_written, "failed": st.segments_failed},
            )
        if kind == "refine":
            st = services.refine(settings, vid, progress=progress, cancel=cancel)
            return Outcome(
                "refine",
                f"biên tập lại: sửa {st.segments_written} đoạn, lỗi {st.segments_failed}",
                {"written": st.segments_written, "failed": st.segments_failed},
            )
        if kind == "auto-review":
            rep = services.auto_review(settings, vid, progress=progress, cancel=cancel)
            numbers: dict[str, int | str] = {
                "fixed": rep.auto_fixed + rep.editor_edits,
                "dismissed": rep.auto_dismissed,
                "escalated": rep.escalated,
                "open": rep.open_issues,
            }
            did = (
                f"sửa {rep.auto_fixed + rep.editor_edits}, "
                f"bỏ qua {rep.auto_dismissed}, còn {rep.open_issues}"
            )
            missed = rep.chapters_unscored
            if missed:
                numbers["unscored"] = missed
            if rep.overall_score is None:
                return Outcome(
                    "auto_review_unscored",
                    f"tổng duyệt AI: model không chấm được điểm ({missed} chương) · {did}",
                    numbers,
                )
            numbers["score"] = rep.overall_score
            return Outcome(
                "auto_review_partial" if missed else "auto_review",
                f"tổng duyệt AI: {rep.overall_score}/100 · {did}"
                + (f"; {missed} chương chưa chấm được" if missed else ""),
                numbers,
            )
        if kind == "resolve-issues":
            acts, rejected, rounds_run = services.resolve_issues(
                settings, vid, progress=progress, cancel=cancel
            )
            fixed = sum(1 for a in acts if a.action == "fix")
            dismissed = sum(1 for a in acts if a.action == "dismiss")
            escalated = sum(1 for a in acts if a.action == "escalate")
            return Outcome(
                "resolve_issues",
                f"tự xử lý QA ({rounds_run} lượt): sửa {fixed}, bỏ qua {dismissed}, "
                f"chờ xem {escalated}, từ chối {rejected}",
                {
                    "rounds": rounds_run,
                    "fixed": fixed,
                    "dismissed": dismissed,
                    "escalated": escalated,
                    "rejected": rejected,
                },
            )
        if kind == "segments" and lines is not None:
            st = services.retranslate_segments(
                settings,
                vid,
                list(lines.segment_ids),
                issue_code=lines.issue_code,
                note=lines.note,
                progress=progress,
                cancel=cancel,
            )
            skipped = st.skipped_locked + st.skipped_untranslated + st.skipped_missing
            if not st.segments_sent and skipped:
                # Nothing was sent: say why rather than "dịch lại 0 dòng".
                return Outcome(
                    "segments_skipped",
                    f"không dịch lại dòng nào: {st.skipped_locked} đã sửa tay, "
                    f"{st.skipped_untranslated} chưa dịch, {st.skipped_missing} không thuộc tập",
                    {
                        "locked": st.skipped_locked,
                        "untranslated": st.skipped_untranslated,
                        "missing": st.skipped_missing,
                    },
                )
            return Outcome(
                "segments",
                f"dịch lại {st.segments_written} dòng, lỗi {st.segments_failed}",
                {"written": st.segments_written, "failed": st.segments_failed},
            )
        if kind == "compare" and compare is not None:
            run = pipeline.compare(
                settings,
                vid,
                compare.route_a,
                compare.route_b,
                budget_usd=compare.budget_usd,
                progress=progress,
                cancel=cancel,
            )
            # No model names here: the job row is on screen before the reader picks.
            return Outcome(
                "compare",
                f"so sánh hai model trên “{run.chapter}”: chọn bản hay hơn để biết model nào",
                {"chapter": run.chapter, "run": run.run_id},
            )
        if kind in ("pipeline", "sample"):
            sample = services.sample_chapter(settings, vid) if kind == "sample" else None
            res = pipeline.run(
                settings,
                vid,
                review_characters=review_characters,
                chapter_ids=[sample.chapter_id] if sample is not None else None,
                progress=progress,
                cancel=cancel,
            )
            if res.stopped_for_review:
                if n := services.flagged_pairs(settings, vid):
                    return Outcome(
                        "pipeline_review_pairs",
                        f"chờ xem {n} cặp xưng hô bị đánh dấu ở trang Sổ tay, "
                        "duyệt sổ tay rồi bấm dịch tiếp",
                        {"pairs": n},
                    )
                return Outcome(
                    "pipeline_review", "chờ xem nhân vật: duyệt sổ tay rồi bấm dịch tiếp"
                )
            if sample is not None:
                return Outcome(
                    "sample",
                    f"dịch thử “{sample.title}”: {res.written} đoạn, lỗi {res.failed}",
                    {"chapter": sample.title, "written": res.written, "failed": res.failed},
                )
            if res.failed:
                return Outcome(
                    "pipeline_failed",
                    f"dừng sau bước dịch: {res.failed} đoạn lỗi; bấm dịch tiếp để thử lại",
                    {"failed": res.failed},
                )
            return Outcome(
                "pipeline_done", f"xong: dịch {res.written} đoạn", {"written": res.written}
            )
        if kind == "reference-learn":
            lr = services.learn_from_reference(settings, vid, progress=progress, cancel=cancel)
            return Outcome(
                "reference_learn",
                f"học từ bản dịch: thêm {lr.added}, cập nhật {lr.updated}, "
                f"khớp {lr.confirmed}, gợi ý {lr.proposals}",
                {
                    "added": lr.added,
                    "updated": lr.updated,
                    "confirmed": lr.confirmed,
                    "proposals": lr.proposals,
                    "failed": lr.failed_batches,
                },
            )
        issues = len(services.qa(settings, vid))  # kind == "qa"
        return Outcome("qa", f"{issues} vấn đề", {"issues": issues})

    return run


def start_checked(
    manager: JobManager,
    settings: Settings,
    vid: int,
    kind: str,
    *,
    scene_id: int | None = None,
    chars: str = "",
    lines: LineSelection | None = None,
    review_characters: bool = False,
    compare: CompareSpec | None = None,
) -> tuple[int, bool]:
    """Start a job on an active volume → ``(job id, created)``; NotFoundError for an unknown
    id, StoreError for an archived one (an old tab must not spend money on a replaced
    volume), ModelNotReadyError (a StoreError) when a model it needs has no key yet,
    UnknownJobError."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, vid)
    fn = job_fn(
        settings,
        vid,
        kind,
        scene_id=scene_id,
        chars=chars,
        lines=lines,
        review_characters=review_characters,
        compare=compare,
    )
    if compare is not None:
        # Identical, free or malformed models are refused even while another job runs.
        choices = services.compare_routes(compare.route_a, compare.route_b)
    if manager.running(vid) is None:
        # A missing key would only fail inside the job, after the cost question; say it now.
        # A running job is returned as is below, whatever its models.
        services.require_ready(settings, _stages_for(settings, vid, kind))
        if (
            kind in ("auto-review", "resolve-issues")
            or (kind == "refine" and settings.refine_mode == "editor")
            # Not "sample": a trial stops before editing and the AI review (pipeline.SAMPLE_STEPS).
            or (kind == "pipeline" and (settings.auto_review or settings.refine_mode == "editor"))
        ):
            services.require_review_ready(settings)
        if compare is not None:
            services.require_compare_ready(settings, choices)
    return manager.start_or_get(vid, kind, fn)


def _stages_for(settings: Settings, vid: int, kind: str) -> tuple[services.PaidStage, ...]:
    if kind == "qa":
        return ()  # checks only, no model
    if kind == "prescan":
        return services.PRESCAN_STAGES
    if kind in ("pipeline", "sample"):
        return pipeline.paid_stages(settings, vid)
    if kind == "reference-learn":
        return ("prescan_map",)
    if kind == "compare":
        return pipeline.compare_stages(settings, vid)  # plus its own two models
    if kind in ("auto-review", "resolve-issues"):
        return ()  # checked via services.require_review_ready above
    return ("translate",)  # every redo, pronoun fix and refine (session) use it


# A job kind of its own, outside JobKind: it is started for a series (POST
# /series/{id}/queue), never through a volume's job route (ADR-0021).
SERIES_QUEUE = "series-queue"
# Share of one volume's slot on the series progress bar taken by reading ahead.
_PRESCAN_SHARE = 0.2

MoveTo = Callable[[int], None]


def series_queue_fn(
    settings: Settings,
    series_id: int,
    todo: list[repo.VolumeRow],
    budget_usd: float | None,
    move: MoveTo,
) -> JobFn:
    """The app's "translate whole series": :func:`services.run_series_queue` without
    auto-approve (the stop for notebook review is the point), its row following the volume it
    is on, its progress spread over the volumes it had left when it started."""
    slot = {v.id: i for i, v in enumerate(todo)}
    width = 1.0 / max(1, len(todo))

    def run(progress: Progress, cancel: threading.Event) -> Outcome:
        span = [0.0, width]  # [start, width] of the step that runs now

        def on_step(vid: int, step: services.QueueStep) -> None:
            move(vid)
            start = slot.get(vid, 0) * width
            if step == "prescan":
                span[:] = [start, width * _PRESCAN_SHARE]
            else:
                span[:] = [start + width * _PRESCAN_SHARE, width * (1 - _PRESCAN_SHARE)]
            progress(span[0], "bắt đầu")

        def step_progress(frac: float, message: str) -> None:
            progress(span[0] + span[1] * min(max(frac, 0.0), 1.0), message)

        res = services.run_series_queue(
            settings,
            series_id,
            progress=step_progress,
            cancel=cancel,
            series_budget_usd=budget_usd,
            on_step=on_step,
            # Only what the manager holds: a volume imported since the start is held by no one.
            only=set(slot),
        )
        done = len(res.translated)
        at = res.waiting_for if res.waiting_for is not None else res.failed
        if at is None:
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
        if isinstance(cause, Cancelled | PrescanCancelled | NetworkDownError):
            raise cause  # stopped or paused like any job: the manager says so
        if cause is None:  # lines failed: a rerun retries only those
            data = {**where, "failed": res.segments_failed, "detail": res.error}
            return Outcome(
                "queue_failed_lines",
                f"dừng ở {name}: {res.error}",
                data,
                status="failed",
            )
        data = {**_error_data(cause, res.error), **where}
        if isinstance(cause, BudgetExceededError):
            return Outcome("queue_budget", f"dừng ở {name}: {res.error}", data, status="failed")
        if isinstance(cause, LLMError) and "error_code" not in data:
            data.update(error_code=llm_error_code(cause), reason=res.error)
        return Outcome("queue_failed", f"dừng ở {name}: {res.error}", data, status="failed")

    return run


def start_series_queue(
    manager: JobManager, settings: Settings, series_id: int, budget_usd: float | None
) -> tuple[int, bool]:
    """Start (or return the running) queue of a series → ``(job id, created)``.

    NotFoundError for an unknown series; StoreError (409) when the series has no volume left
    or one of its volumes already runs a job; ModelNotReadyError when a model it needs has no
    key yet."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        volumes = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
    if not volumes:
        raise coded(StoreError("bộ truyện này không còn tập nào"), "series_empty")
    running = manager.running_series(series_id)
    if running is not None:
        return running, False
    todo = services.queue_volumes(settings, series_id)
    services.require_ready(settings, pipeline.queue_stages(settings, [v.id for v in todo]))
    first = (todo or volumes)[0].id
    return manager.start_series(
        series_id,
        [v.id for v in volumes],
        first,
        lambda move: series_queue_fn(settings, series_id, todo, budget_usd, move),
    )


class JobEvent(BaseModel):
    """One SSE ``job`` event: the job row plus what its volume has cost so far."""

    job: repo.JobRow
    volume_cost_usd: float


class RouteEvent(BaseModel):
    """One SSE ``route`` event: a job's model route changed (by the user or an account error)."""

    volume_id: int
    reason: str  # "user" | "account_error"
    model: str  # model translating from now on
    route: list[str]
    at: str


class JobWatcher:
    """Turns job rows into change events for ``/api/v1/events``.

    Polls the DB, so jobs from every thread (and another process on the same DB) show up. The
    first poll is a snapshot — every running job plus the ``SNAPSHOT`` latest ones — so a
    client that (re)connects learns of a job that finished while it was away; later polls
    report new jobs and every change of a running one. Events carry the full row: a client
    applies them idempotently.
    """

    SNAPSHOT = 20

    def __init__(self, db_path: Path) -> None:
        self._conn = connect(db_path)
        row = self._conn.execute("SELECT COALESCE(MAX(id), 0) FROM job").fetchone()
        self._after: int = max(0, row[0] - self.SNAPSHOT)
        self._seen: dict[int, repo.JobRow] = {}
        self._event_after = repo.last_event_id(self._conn)

    def poll(self) -> list[JobEvent]:
        rows = repo.jobs_for_events(self._conn, after_id=self._after, ids=list(self._seen))
        changed = [r for r in rows if self._seen.get(r.id) != r]
        # Only running jobs are asked for again; a finished one has had its last event.
        self._after = max([self._after, *(r.id for r in rows)])
        self._seen = {r.id: r for r in rows if r.status == "running"}
        costs = {
            v: repo.volume_cost(self._conn, v).cost_usd for v in {r.volume_id for r in changed}
        }
        return [JobEvent(job=r, volume_cost_usd=costs[r.volume_id]) for r in changed]

    def poll_routes(self) -> list[RouteEvent]:
        """Model switches applied since the last call (no snapshot: GET .../route has it)."""
        rows = repo.events_after(self._conn, after_id=self._event_after, kind=services.ROUTE_EVENT)
        if rows:
            self._event_after = rows[-1].id
        return [
            RouteEvent(
                volume_id=r.volume_id or 0,
                reason=r.payload.get("reason", ""),
                model=r.payload.get("model", ""),
                route=list(r.payload.get("route", [])),
                at=r.created_at,
            )
            for r in rows
        ]

    def close(self) -> None:
        self._conn.close()


class JobLock:
    """The file lock a running job holds from before its row can be seen until the row is
    closed. The OS drops it when the process dies, so a lock that can be taken means that
    nobody runs the job: no process id to be reused, nothing to clean up after a crash."""

    def __init__(self, path: Path, handle: IO[bytes]) -> None:
        self._path = path
        self._handle = handle

    @staticmethod
    def path(folder: Path, job_id: int) -> Path:
        return folder / f"job-{job_id}.lock"

    @classmethod
    def take(cls, folder: Path, job_id: int, volume_id: int) -> JobLock:
        folder.mkdir(parents=True, exist_ok=True)
        path = cls.path(folder, job_id)
        handle = filelock.open_lock_file(path)
        if not filelock.try_lock(handle):  # only a restored database reuses a live job's id
            handle.close()
            raise coded(
                StoreError(f"tập {volume_id} đang được một lượt chạy khác xử lý"),
                "volume_busy",
                volume=volume_id,
            )
        return cls(path, handle)

    def release(self, *, closed: bool) -> None:
        """``closed``: the row has ended, so the file has no more use. Otherwise it stays, free
        to take, and tells every window that the row is stale."""
        filelock.unlock(self._handle)  # Windows may take its time when only closed
        self._handle.close()
        if closed:
            _drop_lock_file(self._path)


def _drop_lock_file(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:  # Windows: another window looks at it right now
        logger.debug("không xóa được %s: %s", path, exc)


@dataclass(frozen=True)
class _End:
    """What the last write of a job says."""

    status: str
    outcome: Outcome


class JobManager:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._cancel: dict[int, threading.Event] = {}
        self._running: dict[int, int] = {}  # volume_id -> job_id
        # A series queue holds every volume of its series (ADR-0021): series_id -> job_id, and
        # job_id -> the volumes it holds, so a volume job there is refused, not merged into it.
        self._series: dict[int, int] = {}
        self._held: dict[int, tuple[int, ...]] = {}
        self._unsaved: dict[int, str] = {}  # ended jobs whose last write failed -> why
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._locks = db_path.parent / "locks"
        # Versions up to 0.1.3 gave their jobs no lock of their own, and the first of them on a
        # data dir fails every 'running' row at start. Holding jobs.lock keeps them from failing
        # our live jobs, and tells us that a row without a job lock is nobody's.
        self._owner = filelock.open_lock_file(db_path.parent / "jobs.lock")
        self._first = False
        self._sweep_lock = threading.Lock()
        self._next_sweep = 0.0
        self._close_dead_jobs()

    def close(self) -> None:
        """Release the jobs.lock handle (Windows refuses to move a folder with open handles)."""
        self._closed.set()
        with self._lock:
            self._owner.close()
            self._first = False

    def sweep(self) -> None:
        """Close the rows of jobs whose process is gone. An open window calls this all the time
        (the event stream), so it never shows a dead job as running for long."""
        if not self._sweep_lock.acquire(blocking=False):
            return  # another stream is at it
        try:
            if time.monotonic() < self._next_sweep:
                return
            self._close_dead_jobs()
            self._next_sweep = time.monotonic() + SWEEP_EVERY_S
        # A full disk, or a newer YomiFlow migrated the library: the stream must go on.
        except (sqlite3.Error, StoreError, OSError) as exc:
            self._next_sweep = time.monotonic() + SWEEP_EVERY_S
            logger.warning("chưa dọn được việc dở dang: %s", exc)
        finally:
            self._sweep_lock.release()

    def _close_dead_jobs(self) -> None:
        self._holds_data_dir()
        with open_db(self.db_path) as conn:
            for job_id in repo.running_jobs(conn):
                if self._owner_gone(job_id):
                    self._close_dead_job(conn, job_id)

    def _close_dead_job(self, conn: sqlite3.Connection, job_id: int) -> None:
        try:
            closed = repo.fail_stale_job(conn, job_id)
        except sqlite3.Error as exc:  # a full disk must not keep the app from starting
            logger.warning("chưa đóng được việc %d đã bị ngắt: %s", job_id, exc)
            return  # its lock file stays: a later sweep closes the row
        if closed:
            logger.warning("việc %d bị ngắt: tiến trình chạy nó không còn", job_id)
        _drop_lock_file(JobLock.path(self._locks, job_id))

    def _holds_data_dir(self) -> bool:
        with self._lock:
            if not self._first and not self._owner.closed:
                self._first = filelock.try_lock(self._owner)
            return self._first

    def _owner_gone(self, job_id: int) -> bool:
        with self._lock:
            if job_id in self._cancel or job_id in self._unsaved:
                return False
        try:
            # Not open_lock_file: looking must not create the file of a job that just ended.
            with JobLock.path(self._locks, job_id).open("rb+") as fh:
                if not filelock.try_lock(fh):
                    return False
                filelock.unlock(fh)
                return True
        except FileNotFoundError:  # a row of an older version, see __init__
            return self._holds_data_dir()
        except OSError as exc:
            logger.warning("không xem được khóa của việc %d: %s", job_id, exc)
            return False

    def running(self, volume_id: int) -> int | None:
        with self._lock:
            return self._running.get(volume_id)

    def running_series(self, series_id: int) -> int | None:
        with self._lock:
            return self._series.get(series_id)

    @contextmanager
    def settings_write(self) -> Iterator[None]:
        """Hold off new jobs while the Settings page changes the live Settings.

        Jobs read Settings while they run, so a change waits until none runs; holding the lock
        ``start_or_get`` takes also stops a job from starting halfway through the change, and
        serialises two saves of app-settings.json.
        """
        with self._lock:
            if self._running:
                raise coded(
                    services.SettingsBusyError("đang có job chạy; đổi cài đặt sau khi job xong"),
                    "settings_busy_job",
                )
            yield

    @contextmanager
    def budget_write(self) -> Iterator[None]:
        """Serialise a budget save with other app-settings writes, without waiting for jobs: a
        cap may change while another volume translates (its next step reads the new cap)."""
        with self._lock:
            yield

    def start(self, volume_id: int, kind: str, fn: JobFn) -> int:
        """Run ``fn`` in a thread; one job per volume at a time (returns the running one)."""
        return self.start_or_get(volume_id, kind, fn)[0]

    def start_or_get(self, volume_id: int, kind: str, fn: JobFn) -> tuple[int, bool]:
        """Like :meth:`start`, plus whether a new job was created (decided under the lock)."""
        with self._lock:
            if volume_id in self._running:
                held = self._running[volume_id]
                if held in self._held:
                    # Merging into the queue would answer "already running" for a job the
                    # user did not ask for; say the series is busy instead.
                    raise coded(
                        StoreError("cả bộ đang được dịch theo hàng đợi; dừng hàng đợi trước"),
                        "series_queue_running",
                    )
                return held, False
            job_id, lock, asked_after = self._new_job(volume_id, kind)
            cancel = threading.Event()
            self._cancel[job_id] = cancel
            self._running[volume_id] = job_id
        self._spawn(job_id, (volume_id,), fn, cancel, lock, asked_after)
        return job_id, True

    def _new_job(self, volume_id: int, kind: str) -> tuple[int, JobLock, int]:
        """A 'running' row, its lock, and the last event before it (stop asks come later)."""
        lock: JobLock | None = None
        try:
            # In one transaction: no other window sees the row before its lock is held.
            with open_db(self.db_path) as conn, transaction(conn):
                asked_after = repo.last_event_id(conn)
                job_id = repo.start_job(conn, volume_id=volume_id, kind=kind)
                lock = JobLock.take(self._locks, job_id, volume_id)
        except BaseException:
            if lock is not None:
                lock.release(closed=True)
            raise
        return job_id, lock, asked_after

    def start_series(
        self,
        series_id: int,
        volume_ids: list[int],
        first: int,
        make: Callable[[MoveTo], JobFn],
    ) -> tuple[int, bool]:
        """Start a series queue holding every volume in ``volume_ids``; its row starts on
        ``first``. Returns the running queue of the series if there is one; refuses (coded
        StoreError) while any of those volumes runs a job of its own."""
        with self._lock:
            if series_id in self._series:
                return self._series[series_id], False
            busy = [v for v in volume_ids if v in self._running]
            if busy:
                with open_db(self.db_path) as conn:
                    vol = repo.get_volume(conn, busy[0])
                raise coded(
                    StoreError(
                        f"tập {vol.ordinal} “{vol.title}” đang có việc chạy; đợi xong hoặc "
                        "dừng nó rồi dịch cả bộ"
                    ),
                    "queue_volume_busy",
                    ordinal=vol.ordinal,
                    title=vol.title,
                )
            job_id, lock, asked_after = self._new_job(first, SERIES_QUEUE)
            cancel = threading.Event()
            self._cancel[job_id] = cancel
            self._series[series_id] = job_id
            self._held[job_id] = tuple(volume_ids)
            for v in volume_ids:
                self._running[v] = job_id

        def move(vid: int) -> None:
            with open_db(self.db_path) as conn:
                repo.move_job(conn, job_id, vid)

        self._spawn(job_id, tuple(volume_ids), make(move), cancel, lock, asked_after)
        return job_id, True

    def _spawn(
        self,
        job_id: int,
        volume_ids: tuple[int, ...],
        fn: JobFn,
        cancel: threading.Event,
        lock: JobLock,
        asked_after: int,
    ) -> None:
        thread = threading.Thread(
            target=self._run,
            args=(job_id, volume_ids, fn, cancel, lock, asked_after),
            name=f"job-{job_id}",
            daemon=True,
        )
        try:
            thread.start()
        except RuntimeError:  # no more threads: the row is closed by the next sweep
            self._free(job_id, volume_ids)
            lock.release(closed=False)
            raise

    def stop(self, job_id: int) -> repo.JobRow:
        """Ask the job to stop at its next checkpoint, also one that another window runs, and
        return its row. StoreError (coded) when nobody can be asked."""
        event = self._cancel.get(job_id)
        if event is not None:
            event.set()
        with open_db(self.db_path) as conn:
            row = repo.get_job(conn, job_id)
            if event is not None or row.status != "running":
                return row
            with self._lock:
                unsaved = self._unsaved.get(job_id)
            if unsaved is not None:
                raise coded(
                    StoreError(
                        f"việc này đã dừng nhưng chưa ghi được kết quả ({unsaved}); "
                        "kiểm tra chỗ trống trên ổ đĩa, YomiFlow đang thử lại"
                    ),
                    "job_not_saved",
                    reason=unsaved,
                )
            if self._owner_gone(job_id):
                self._close_dead_job(conn, job_id)
                return repo.get_job(conn, job_id)
            try:
                if JobLock.path(self._locks, job_id).exists():
                    repo.request_stop(conn, row)
                    return row
            except sqlite3.Error as exc:  # full disk: the ask cannot be passed on
                logger.warning("không gửi được yêu cầu dừng việc %d: %s", job_id, exc)
            raise coded(
                StoreError(
                    "việc này do một cửa sổ YomiFlow khác chạy; hãy dừng nó ở cửa sổ đó "
                    "hoặc đóng cửa sổ đó"
                ),
                "job_other_window",
            )

    @contextmanager
    def _heed_other_windows(
        self, job_id: int, asked_after: int, cancel: threading.Event
    ) -> Iterator[None]:
        """Set ``cancel`` when another window asks to stop this job (:meth:`stop`)."""
        done = threading.Event()

        def watch() -> None:
            while not done.wait(STOP_POLL_S):
                try:
                    with open_db(self.db_path) as conn:
                        asked = repo.stop_requested(conn, job_id, after_id=asked_after)
                except (sqlite3.Error, StoreError, OSError) as exc:
                    logger.warning("không đọc được yêu cầu dừng việc %d: %s", job_id, exc)
                    continue
                if asked:
                    cancel.set()
                    return

        watcher = threading.Thread(target=watch, name=f"stop-{job_id}", daemon=True)
        watcher.start()
        try:
            yield
        finally:
            done.set()
            watcher.join(timeout=5)

    def _run(
        self,
        job_id: int,
        volume_ids: tuple[int, ...],
        fn: JobFn,
        cancel: threading.Event,
        lock: JobLock,
        asked_after: int,
    ) -> None:
        end: _End | None = None
        error: str | None = None
        try:
            end = self._work(job_id, fn, cancel, asked_after)
            error = self._save(job_id, end)
        finally:
            self._free(job_id, volume_ids, unsaved=error)
            if error is None:  # saved, or the thread is being torn down (the row is stale)
                lock.release(closed=end is not None)
        if error is not None:
            self._save_later(job_id, end, lock)

    def _free(self, job_id: int, volume_ids: tuple[int, ...], unsaved: str | None = None) -> None:
        with self._lock:
            for vid in volume_ids:
                self._running.pop(vid, None)
            self._cancel.pop(job_id, None)
            self._held.pop(job_id, None)
            self._series = {s: j for s, j in self._series.items() if j != job_id}
            if unsaved is not None:
                self._unsaved[job_id] = unsaved

    def _save(self, job_id: int, end: _End) -> str | None:
        """Close the job's row; why it failed, or None. Always on a connection of its own: the
        job's may be what broke."""
        out = end.outcome
        try:
            # Error text can quote a vendor reply or a command line: no known key is stored.
            data = {k: redact(v) if isinstance(v, str) else v for k, v in out.data.items()}
            with open_db(self.db_path) as conn:
                repo.update_job(
                    conn,
                    job_id,
                    progress=1.0 if end.status == "done" else None,
                    message=redact(out.message),
                    status=end.status,
                    outcome=out.code,
                    outcome_data=data,
                )
        except Exception as exc:  # whatever it is, the row must not stay 'running'
            logger.exception("chưa ghi được kết quả của việc %d", job_id)
            if is_disk_full(exc):
                # Folding the write-ahead log into the database gives its room back, which this
                # line needs little of; else the retries wait for the user to free some.
                with contextlib.suppress(Exception), open_db(self.db_path) as conn:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            return redact(str(exc)) or type(exc).__name__
        return None

    def _save_later(self, job_id: int, end: _End, lock: JobLock) -> None:
        """Retry the last write, holding the job's lock so that no window calls it interrupted.
        Given up after a while, the lock is freed and a later sweep closes the row."""
        give_up = time.monotonic() + SAVE_FOR_S
        pause, saved = SAVE_RETRY_S, False
        try:
            while not saved and time.monotonic() < give_up and not self._closed.wait(pause):
                saved = self._save(job_id, end) is None
                pause = min(pause * 2, SAVE_RETRY_MAX_S)
        finally:
            with self._lock:
                self._unsaved.pop(job_id, None)
            lock.release(closed=saved)

    def _work(self, job_id: int, fn: JobFn, cancel: threading.Event, asked_after: int) -> _End:
        """Run ``fn`` and say how it ended."""
        write_lock = threading.Lock()  # progress is reported from several worker threads
        try:
            with (
                open_db(self.db_path) as conn,
                self._heed_other_windows(job_id, asked_after, cancel),
                keep_awake(f"YomiFlow job {job_id}"),
                disk_full_named(),
            ):

                def progress(frac: float, message: str) -> None:
                    with write_lock:
                        repo.update_job(conn, job_id, progress=frac, message=message)

                outcome = fn(progress, cancel)
            return _End(outcome.status, outcome)
        except Cancelled, PrescanCancelled:
            return _End("cancelled", Outcome("cancelled", "đã dừng (đã lưu tiến độ)"))
        except BudgetExceededError as exc:
            return _End("failed", Outcome("budget", str(exc), _error_data(exc, str(exc))))
        except NetworkDownError as exc:
            # Paused, not failed: what was translated is kept and a resume finishes the rest.
            return _End("cancelled", Outcome("network_down", str(exc), _error_data(exc, str(exc))))
        except LLMError as exc:
            detail = str(exc)
            data = _error_data(exc, detail)
            if "error_code" not in data:  # say what kind of failure, never the class name
                data.update(error_code=llm_error_code(exc), reason=detail)
            return _End("failed", Outcome("llm_error", f"lỗi model: {detail}", data))
        except DiskFullError as exc:
            return _End("failed", Outcome("error", str(exc), _error_data(exc, str(exc))))
        except Exception as exc:  # the thread must always close its job row
            logger.exception("việc %d thất bại", job_id)
            detail = f"{type(exc).__name__}: {exc}"
            return _End("failed", Outcome("error", f"lỗi: {detail}", _error_data(exc, detail)))
