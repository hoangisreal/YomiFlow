"""Background jobs: one thread per job, one job per volume, progress and stop through the DB."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal

from pydantic import ValidationError

from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    ConnectionLostError,
    LLMError,
    NetworkDownError,
    RateLimitError,
    call_of,
    llm_error_code,
)
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.llm.runtime import StopSignal
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import DiskFullError, StoreError, disk_full_named, is_disk_full
from yomiflow.infra.system import filelock
from yomiflow.infra.system.awake import keep_awake
from yomiflow.shared.errors import Cancelled, Params, code_of, coded
from yomiflow.usecases import services

logger = logging.getLogger(__name__)

# An exception nobody expected, in a job or a request: ``ref`` finds its traceback in the log.
INTERNAL_ERROR = "internal_error"
STOP_POLL_S = 1.0  # how often a running job looks for a stop asked in another window
CLOSE_WAIT_S = 3.0  # how long a closing program waits for its jobs; the shell kills it after 5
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


def error_data(exc: BaseException, detail: str) -> Params:
    """A failed job's ``outcome_data``: the Vietnamese ``detail`` plus, when the error has one,
    its stable code and params so the app can say it in its own language (ADR-0011), and for a
    model call the step and the model that failed."""
    data: Params = {"detail": detail}
    found = code_of(exc)
    if found is not None:
        code, params = found
        data.update(params)
        data["error_code"] = code
    call = call_of(exc)
    if call is not None:
        data["at_step"] = services.step_of(call.purpose)
        data["at_model"] = f"{call.provider}:{call.model}"
    return data


JobFn = Callable[[Progress, threading.Event], Outcome]


def resumable(work: JobFn) -> JobFn:
    """Only for jobs with durable checkpoints. Keep the same owner and cancellation signal."""

    def run(progress: Progress, cancel: threading.Event) -> Outcome:
        if isinstance(cancel, StopSignal):
            cancel.resumable = True
        fraction = 0.0
        delay = 30

        def report(done: float, message: str) -> None:
            nonlocal fraction
            fraction = done
            progress(done, message)

        while not cancel.is_set():
            try:
                return work(report, cancel)
            except (
                NetworkDownError,
                ConnectionLostError,
                QuotaExhaustedError,
                RateLimitError,
            ) as exc:
                network = isinstance(exc, NetworkDownError | ConnectionLostError)
                retry = exc.retry_after if isinstance(exc, RateLimitError) else None
                # Subscription agents do not supply an exact reset time.
                seconds = max(1, retry or (delay if network else 900))
                reason = "mạng" if network else "hạn mức"
                progress(fraction, f"chờ {reason} · thử lại @{int(time.time() + seconds)}")
                if cancel.wait(seconds):
                    raise Cancelled from None
                delay = min(300, delay * 2)
        raise Cancelled

    return run


# A job kind of its own, outside JobKind: it is started for a series (POST
# /series/{id}/queue), never through a volume's job route (ADR-0021). Automatic mode has its
# own kind so the job tray and the queue note name it without a new job column (ADR-0025).
SERIES_QUEUE = "series-queue"
SERIES_AUTO = "series-auto"


MoveTo = Callable[[int], None]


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
        self._cancel: dict[int, StopSignal] = {}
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

    def stop_all(self) -> None:
        """The program is about to end: every job stores what it has and stops, instead of
        paying for calls whose answer nobody will store."""
        # Without _lock: a job being started holds it for as long as the database is busy.
        self._closed.set()  # first, so a job missing from the copy below is born stopped
        for cancel in list(self._cancel.values()):
            cancel.set_at_once()

    def close(self, *, wait: float = 0.0) -> None:
        """Stop the jobs, give them ``wait`` seconds to store what they have and close their row,
        and release the jobs.lock handle (Windows refuses to move a folder with open handles)."""
        self.stop_all()
        give_up = time.monotonic() + wait
        while self._cancel and time.monotonic() < give_up:
            time.sleep(0.05)
        # Not for ever: a job being started holds it for as long as the database is busy, and
        # the end of the program closes the file as well.
        if self._lock.acquire(timeout=max(1.0, give_up - time.monotonic())):
            try:
                self._owner.close()
                self._first = False
            finally:
                self._lock.release()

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
    def idle_volumes(self, volume_ids: Iterable[int]) -> Iterator[None]:
        """Hold off new jobs while the library is rearranged; refuses (coded StoreError) when
        one of these volumes is at work, as its run reads the notebook and number it began with."""
        with self._lock:
            busy = next((v for v in volume_ids if v in self._running), None)
            if busy is not None:
                with open_db(self.db_path) as conn:
                    vol = repo.get_volume(conn, busy)
                raise coded(
                    StoreError(
                        f"tập {vol.ordinal} “{vol.title}” của bộ {vol.series_name!r} đang có việc "
                        "chạy; đợi xong hoặc dừng nó rồi thử lại"
                    ),
                    "series_volume_busy",
                    ordinal=vol.ordinal,
                    title=vol.title,
                    series=vol.series_name,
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
            cancel = self._new_cancel(job_id)
            self._running[volume_id] = job_id
        self._spawn(job_id, (volume_id,), fn, cancel, lock, asked_after)
        return job_id, True

    def _new_cancel(self, job_id: int) -> StopSignal:
        cancel = self._cancel[job_id] = StopSignal()  # before the look: see stop_all
        if self._closed.is_set():
            cancel.set_at_once()
        return cancel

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
        logger.info("việc %d bắt đầu: %s, tập %d", job_id, kind, volume_id)
        return job_id, lock, asked_after

    def start_series(
        self,
        series_id: int,
        volume_ids: list[int],
        first: int,
        make: Callable[[MoveTo], JobFn],
        *,
        kind: str = SERIES_QUEUE,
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
            job_id, lock, asked_after = self._new_job(first, kind)
            cancel = self._new_cancel(job_id)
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
        started = time.monotonic()
        try:
            end = self._work(job_id, fn, cancel, asked_after)
            self._log_end(job_id, end, time.monotonic() - started)
            error = self._save(job_id, end)
        finally:
            self._free(job_id, volume_ids, unsaved=error)
            if error is None:  # saved, or the thread is being torn down (the row is stale)
                lock.release(closed=end is not None)
        if error is not None:
            self._save_later(job_id, end, lock)

    @staticmethod
    def _log_end(job_id: int, end: _End, seconds: float) -> None:
        out = end.outcome
        where = " ".join(
            f"{k}={out.data[k]}" for k in ("error_code", "at_step", "at_model") if k in out.data
        )
        logger.log(
            logging.WARNING if end.status == "failed" else logging.INFO,
            "việc %d kết thúc sau %.0f giây: %s/%s: %s %s",
            job_id,
            seconds,
            end.status,
            out.code,
            out.message,
            where,
        )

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
                    log=True,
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
        last_progress: tuple[float, str] | None = None
        try:
            with (
                open_db(self.db_path) as conn,
                self._heed_other_windows(job_id, asked_after, cancel),
                keep_awake(f"YomiFlow job {job_id}"),
                disk_full_named(),
            ):

                def progress(frac: float, message: str) -> None:
                    nonlocal last_progress
                    clean = redact(message)
                    with write_lock:
                        if (frac, clean) == last_progress:
                            return
                        last_progress = (frac, clean)
                        repo.update_job(conn, job_id, progress=frac, message=clean, log=True)

                if cancel.is_set():  # some jobs pay for a call before their first look
                    raise Cancelled
                outcome = fn(progress, cancel)
            return _End(outcome.status, outcome)
        except Cancelled:
            return _End("cancelled", Outcome("cancelled", "đã dừng (đã lưu tiến độ)"))
        except BudgetExceededError as exc:
            return _End("failed", Outcome("budget", str(exc), error_data(exc, str(exc))))
        except NetworkDownError as exc:
            # Paused, not failed: what was translated is kept and a resume finishes the rest.
            return _End("cancelled", Outcome("network_down", str(exc), error_data(exc, str(exc))))
        except LLMError as exc:
            detail = str(exc)
            data = error_data(exc, detail)
            if "error_code" not in data:  # say what kind of failure, never the class name
                data.update(error_code=llm_error_code(exc), reason=detail)
            return _End("failed", Outcome("llm_error", f"lỗi model: {detail}", data))
        except DiskFullError as exc:
            return _End("failed", Outcome("error", str(exc), error_data(exc, str(exc))))
        except Exception as exc:  # the thread must always close its job row
            logger.exception("việc %d thất bại", job_id)
            detail = type(exc).__name__
            if not isinstance(exc, ValidationError):  # it quotes its input, maybe the book
                detail += f": {exc}"
            data = error_data(exc, detail)
            # A bug of ours: say where its traceback is (a StoreError explains itself).
            if "error_code" not in data and not isinstance(exc, StoreError):
                data.update(error_code=INTERNAL_ERROR, reason=detail, ref=f"việc {job_id}")
            return _End("failed", Outcome("error", f"lỗi: {detail}", data))
