"""Background jobs for API v1: one thread per job, progress + stop via the DB;
:class:`JobWatcher` turns job rows into SSE events."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from pydantic import BaseModel

from yomiflow import filelock, pipeline, services
from yomiflow.awake import keep_awake
from yomiflow.config import Settings
from yomiflow.errors import Params, code_of, coded
from yomiflow.llm.errors import BudgetExceededError, LLMError, NetworkDownError, llm_error_code
from yomiflow.llm.keys import redact
from yomiflow.prescan.phase1 import Cancelled as PrescanCancelled
from yomiflow.store import repo
from yomiflow.store.db import connect, open_db
from yomiflow.translate.engine import Cancelled

logger = logging.getLogger(__name__)

Progress = Callable[[float, str], None]


@dataclass(frozen=True)
class Outcome:
    """How a job ended: a stable ``code`` + numbers for the app (it translates them), and the
    Vietnamese ``message`` the CLI and older clients show."""

    code: str
    message: str
    data: dict[str, int | str] = field(default_factory=dict)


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
    "segments",
    "pipeline",
    "sample",  # a trial: read ahead, translate the first real chapter, check it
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
    if kind == "compare":
        return pipeline.compare_stages(settings, vid)  # plus its own two models
    return ("translate",)  # every redo, pronoun fix and refine (session) use it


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


class JobManager:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self._cancel: dict[int, threading.Event] = {}
        self._running: dict[int, int] = {}  # volume_id -> job_id
        self._lock = threading.Lock()
        # Only the first live manager on a data dir may call 'running' rows stale: serve and
        # the desktop sidecar can share one DB, and failing the other's live jobs would show
        # a job as failed while it keeps spending. The OS drops the lock when we die.
        self._owner = filelock.open_lock_file(db_path.parent / "jobs.lock")
        if filelock.try_lock(self._owner):
            with open_db(db_path) as conn:
                repo.fail_stale_jobs(conn)
        else:
            logger.info("another YomiFlow process runs jobs on this data dir; stale rows kept")

    def close(self) -> None:
        """Release the jobs.lock handle (Windows refuses to move a folder with open handles)."""
        self._owner.close()

    def running(self, volume_id: int) -> int | None:
        with self._lock:
            return self._running.get(volume_id)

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
                return self._running[volume_id], False
            with open_db(self.db_path) as conn:
                job_id = repo.start_job(conn, volume_id=volume_id, kind=kind)
            cancel = threading.Event()
            self._cancel[job_id] = cancel
            self._running[volume_id] = job_id
        thread = threading.Thread(
            target=self._run,
            args=(job_id, volume_id, fn, cancel),
            name=f"job-{job_id}",
            daemon=True,
        )
        thread.start()
        return job_id, True

    def stop(self, job_id: int) -> None:
        event = self._cancel.get(job_id)
        if event is not None:
            event.set()

    def _run(self, job_id: int, volume_id: int, fn: JobFn, cancel: threading.Event) -> None:
        conn = connect(self.db_path)
        write_lock = threading.Lock()  # progress is reported from several worker threads

        def progress(frac: float, message: str) -> None:
            with write_lock:
                repo.update_job(conn, job_id, progress=frac, message=message)

        def finish(out: Outcome, status: str, progress: float | None = None) -> None:
            # Error text can quote a vendor reply or a command line: no known key is stored.
            data = {k: redact(v) if isinstance(v, str) else v for k, v in out.data.items()}
            repo.update_job(
                conn,
                job_id,
                progress=progress,
                message=redact(out.message),
                status=status,
                outcome=out.code,
                outcome_data=data,
            )

        try:
            with keep_awake(f"YomiFlow job {job_id}"):
                outcome = fn(progress, cancel)
            finish(outcome, "done", progress=1.0)
        except Cancelled, PrescanCancelled:
            finish(Outcome("cancelled", "đã dừng (đã lưu tiến độ)"), "cancelled")
        except BudgetExceededError as exc:
            finish(Outcome("budget", str(exc), _error_data(exc, str(exc))), "failed")
        except NetworkDownError as exc:
            # Paused, not failed: what was translated is kept and a resume finishes the rest.
            finish(Outcome("network_down", str(exc), _error_data(exc, str(exc))), "cancelled")
        except LLMError as exc:
            detail = str(exc)
            data = _error_data(exc, detail)
            if "error_code" not in data:  # say what kind of failure, never the class name
                data.update(error_code=llm_error_code(exc), reason=detail)
            finish(Outcome("llm_error", f"lỗi model: {detail}", data), "failed")
        except Exception as exc:  # the thread must always close its job row
            logger.exception("việc %d thất bại", job_id)
            detail = f"{type(exc).__name__}: {exc}"
            finish(Outcome("error", f"lỗi: {detail}", _error_data(exc, detail)), "failed")
        finally:
            conn.close()
            with self._lock:
                self._running.pop(volume_id, None)
                self._cancel.pop(job_id, None)
