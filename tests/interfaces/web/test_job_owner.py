"""Two windows (processes) on one library: who owns a running job, stopping it from the other
window, and a job row that always closes, even when its last write fails."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.yf_helpers import fixture_volume

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect as db_connect
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs import manager as jobs
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.config import Settings


class Library:
    def __init__(self, folder: Path) -> None:
        made, conn, self.vol = fixture_volume(folder)
        conn.close()
        self.settings = Settings(data_dir=folder).all_on("echo")
        self.db = made.rename(self.settings.db_path)

    def window(self) -> TestClient:
        """One more app window: its own server and job manager on the same library."""
        return TestClient(base_url="http://localhost", app=create_app(self.settings))

    def row(self, job_id: int) -> repo.JobRow:
        with open_db(self.db) as conn:
            return repo.get_job(conn, job_id)


@pytest.fixture
def library(tmp_path: Path) -> Library:
    return Library(tmp_path)


def _manager(window: TestClient) -> JobManager:
    manager = window.app.state.jobs  # type: ignore[attr-defined]
    assert isinstance(manager, JobManager)
    return manager


def _until(check: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def _shown(window: TestClient, job_id: int) -> str:
    """The job's status as the window's page gets it (first events of a stream)."""
    with window.stream("GET", "/api/v1/events?limit=1") as reply:
        for line in reply.iter_lines():
            if line.startswith("data: "):
                job = json.loads(line.removeprefix("data: "))["job"]
                assert job["id"] == job_id
                return str(job["status"])
    raise AssertionError("no event")


def _until_stopped(_progress: Progress, cancel: threading.Event) -> Outcome:
    if not cancel.wait(20):
        return Outcome("qa", "never stopped")
    raise Cancelled


CHILD = """
import sys, threading
from pathlib import Path
from yomiflow.shared.errors import Cancelled
from yomiflow.interfaces.web.jobs.manager import JobManager

def work(progress, cancel):
    progress(0.1, "x")
    cancel.wait(60)
    raise Cancelled

manager = JobManager(Path(sys.argv[1]))
print(manager.start(int(sys.argv[2]), "translate", work), flush=True)
threading.Event().wait(60)
"""


def _other_process(library: Library) -> tuple[subprocess.Popen[str], int]:
    child = subprocess.Popen(
        [sys.executable, "-c", CHILD, str(library.db), str(library.vol)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert child.stdout is not None
    return child, int(child.stdout.readline())


def test_stop_in_another_process_stops_the_job(library: Library) -> None:
    child, job_id = _other_process(library)
    try:
        window = library.window()
        assert _shown(window, job_id) == "running"
        assert window.post(f"/api/v1/jobs/{job_id}/stop").status_code == 200
        _until(lambda: library.row(job_id).status == "cancelled")
    finally:
        child.kill()
        child.communicate()


def test_a_job_of_a_killed_process_ends_in_the_window_that_stays_open(library: Library) -> None:
    child, job_id = _other_process(library)
    window = library.window()
    try:
        assert _shown(window, job_id) == "running"
    finally:
        child.kill()
        child.communicate()
    _until(lambda: _shown(window, job_id) == "failed")
    assert library.row(job_id).outcome == "interrupted"
    assert not list((library.db.parent / "locks").glob("job-*"))


def test_stop_closes_a_job_whose_owner_is_dead(library: Library) -> None:
    window = library.window()
    child, job_id = _other_process(library)
    child.kill()
    child.communicate()

    def stopped() -> bool:
        reply = window.post(f"/api/v1/jobs/{job_id}/stop")
        assert reply.status_code == 200
        return bool(reply.json()["status"] == "failed")

    _until(stopped)  # Windows may free a dead process's lock a moment later
    assert library.row(job_id).outcome == "interrupted"


def test_reopening_a_window_keeps_the_live_job_of_the_other(library: Library) -> None:
    first, second = library.window(), library.window()
    job_id = _manager(second).start(library.vol, "translate", _until_stopped)
    _manager(first).close()  # the window that came first is closed, then opened again
    again = library.window()
    try:
        assert _shown(again, job_id) == "running"
        assert library.row(job_id).status == "running"
    finally:
        _manager(second).stop(job_id)
    _until(lambda: library.row(job_id).status == "cancelled")


def test_stop_reaches_a_series_queue_of_another_window(library: Library) -> None:
    first, second = library.window(), library.window()
    with open_db(library.db) as conn:
        series = repo.get_volume(conn, library.vol).series_id
    job_id, _created = _manager(first).start_series(
        series, [library.vol], library.vol, lambda _move: _until_stopped
    )
    assert second.post(f"/api/v1/jobs/{job_id}/stop").status_code == 200
    _until(lambda: library.row(job_id).status == "cancelled")
    _until(lambda: _manager(first).running_series(series) is None)


def test_stop_is_refused_when_the_owner_cannot_be_asked(library: Library) -> None:
    """An older version still open in another window: its rows have no lock of their own."""
    old = library.window()
    window = library.window()
    with open_db(library.db) as conn:
        job_id = repo.start_job(conn, volume_id=library.vol, kind="translate")
    reply = window.post(f"/api/v1/jobs/{job_id}/stop")
    assert (reply.status_code, reply.json()["code"]) == (409, "job_other_window")
    assert _shown(window, job_id) == "running"
    _manager(old).close()  # it is closed: nobody can be running the job any more
    _until(lambda: _shown(window, job_id) == "failed")


# ------------------------------------------------------------------ the last write of a job
class DiskFull:
    """Every closing write of a job fails while ``full``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.full = True
        real = repo.update_job

        def update(conn: sqlite3.Connection, job_id: int, **kw: Any) -> None:
            if self.full and kw.get("status") is not None:
                raise sqlite3.OperationalError("database or disk is full")
            real(conn, job_id, **kw)

        monkeypatch.setattr(repo, "update_job", update)
        monkeypatch.setattr(jobs, "SAVE_RETRY_S", 0.05)


def test_a_failed_last_write_is_retried_and_frees_the_volume(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = DiskFull(monkeypatch)
    window = library.window()
    manager = _manager(window)

    def fails(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise sqlite3.OperationalError("database or disk is full")

    job_id = manager.start(library.vol, "translate", fails)
    _until(lambda: manager.running(library.vol) is None)
    assert _shown(window, job_id) == "running"  # not taken for a dead job meanwhile
    reply = window.post(f"/api/v1/jobs/{job_id}/stop")
    assert (reply.status_code, reply.json()["code"]) == (409, "job_not_saved")
    assert reply.json()["params"] == {"reason": "database or disk is full"}
    disk.full = False
    _until(lambda: library.row(job_id).status == "failed")
    row = library.row(job_id)
    assert (row.outcome, (row.outcome_data or {}).get("error_code")) == ("error", "disk_full")
    assert manager.start(library.vol, "qa", lambda _p, _c: Outcome("qa", "ok")) != job_id


def test_a_finished_job_stays_finished_when_its_last_write_is_late(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = DiskFull(monkeypatch)
    manager = JobManager(library.db)
    job_id = manager.start(library.vol, "qa", lambda _p, _c: Outcome("qa", "ok", {"issues": 2}))
    _until(lambda: manager.running(library.vol) is None)
    disk.full = False
    _until(lambda: library.row(job_id).status != "running")
    row = library.row(job_id)
    assert (row.status, row.outcome, row.outcome_data) == ("done", "qa", {"issues": 2})


def test_a_row_that_could_not_be_closed_in_time_is_closed_later(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    DiskFull(monkeypatch)  # for good
    monkeypatch.setattr(jobs, "SAVE_FOR_S", 0.2)
    window = library.window()
    job_id = _manager(window).start(library.vol, "qa", lambda _p, _c: Outcome("qa", "ok"))
    _until(lambda: _shown(window, job_id) == "failed")


def test_a_database_that_cannot_be_opened_frees_the_volume(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = JobManager(library.db)
    real, broken = db_connect, threading.Event()
    broken.set()

    def connect(path: Path) -> sqlite3.Connection:
        if broken.is_set() and threading.current_thread().name.startswith("job-"):
            raise sqlite3.OperationalError("unable to open database file")
        return real(path)

    # Reached through open_db, which the job thread uses.
    monkeypatch.setattr("yomiflow.infra.store.db.connect", connect)
    monkeypatch.setattr(jobs, "SAVE_RETRY_S", 0.05)
    monkeypatch.setattr(threading, "excepthook", lambda _args: None)
    job_id = manager.start(library.vol, "qa", lambda _p, _c: Outcome("qa", "ok"))
    _until(lambda: manager.running(library.vol) is None)
    broken.clear()
    _until(lambda: library.row(job_id).status == "failed")
    assert "unable to open database file" in library.row(job_id).message


def test_the_app_opens_on_a_full_disk_and_closes_the_dead_job_later(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    with open_db(library.db) as conn:
        job_id = repo.start_job(conn, volume_id=library.vol, kind="translate")
    real, full = repo.fail_stale_job, threading.Event()
    full.set()

    def close(conn: sqlite3.Connection, dead: int) -> bool:
        if full.is_set():
            raise sqlite3.OperationalError("database or disk is full")
        return real(conn, dead)

    monkeypatch.setattr(repo, "fail_stale_job", close)
    window = library.window()
    assert _shown(window, job_id) == "running"
    full.clear()
    _until(lambda: _shown(window, job_id) == "failed")


CLOSING = """
import sys, threading, time
from yomiflow.interfaces import sidecar
from yomiflow.shared.errors import Cancelled

at_work = threading.Event()

def work(progress, cancel):
    at_work.set()
    if not cancel.wait(20):
        return None
    time.sleep(0.5)  # an answer still on its way, then stored
    progress(0.5, "stored")
    raise Cancelled

real = sidecar.create_app

def create_app(*args, **kwargs):
    app = real(*args, **kwargs)
    app.state.jobs.start(int(sys.argv[1]), "translate", work)
    at_work.wait(10)
    return app

sidecar.create_app = create_app
sys.exit(sidecar.main())
"""


def test_closing_the_app_stops_its_jobs_and_waits_for_what_they_store(library: Library) -> None:
    env = {**os.environ, "YOMIFLOW_DATA_DIR": str(library.settings.data_dir)}
    app = subprocess.Popen(
        [sys.executable, "-c", CLOSING, str(library.vol)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    assert app.stdin is not None and app.stdout is not None
    try:
        app.stdin.write("t" * 64 + "\n")
        app.stdin.flush()
        assert app.stdout.readline().startswith("READY")
        with open_db(library.db) as conn:
            [job_id] = repo.running_jobs(conn)
        app.stdin.close()
        assert app.wait(timeout=10) == 0
    finally:
        if app.poll() is None:
            app.kill()
            app.wait()
        app.stdout.close()
    row = library.row(job_id)
    assert (row.status, row.progress) == ("cancelled", 0.5)  # not "interrupted" at the next start


def test_a_job_started_while_the_app_closes_is_stopped_at_once(library: Library) -> None:
    manager = JobManager(library.db)
    first = manager.start(library.vol, "translate", _until_stopped)
    manager.close(wait=10)
    assert library.row(first).status == "cancelled"
    ran: list[int] = []

    def pays_first(_progress: Progress, _cancel: threading.Event) -> Outcome:
        ran.append(1)
        return Outcome("qa", "done")

    late = manager.start(library.vol, "translate", pays_first)
    _until(lambda: library.row(late).status != "running", timeout=5)
    assert library.row(late).status == "cancelled" and not ran


def test_closing_stops_the_jobs_while_another_one_waits_for_the_database(library: Library) -> None:
    manager = JobManager(library.db)
    running = manager.start(library.vol, "translate", _until_stopped)
    with manager._lock:  # start() holds it until its row is written: up to 30 s on a busy file
        closing = threading.Thread(target=manager.stop_all, daemon=True)
        closing.start()
        closing.join(timeout=5)
        assert not closing.is_alive()
        started = time.monotonic()
        manager.close(wait=0.1)
        assert time.monotonic() - started < 5
    _until(lambda: library.row(running).status == "cancelled")
    manager.close(wait=10)


def test_ending_yomiflow_serve_stops_its_jobs_too(library: Library) -> None:
    with library.window() as window:
        job_id = _manager(window).start(library.vol, "translate", _until_stopped)
    assert library.row(job_id).status == "cancelled"


def test_close_during_quota_wait_then_resume_from_first_unfinished_scene(
    library: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm.cli import QuotaExhaustedError
    from yomiflow.infra.llm.mock import EchoProvider
    from yomiflow.infra.llm.types import LLMRequest, LLMResult

    library.settings.concurrency = 1
    sent: list[str] = []
    complete = EchoProvider.complete

    def interrupted(provider: EchoProvider, request: LLMRequest) -> LLMResult:
        sent.append(request.messages[-1].content)
        if len(sent) == 2:
            raise QuotaExhaustedError("quota")
        return complete(provider, request)

    monkeypatch.setattr(EchoProvider, "complete", interrupted)
    url = f"/api/v1/volumes/{library.vol}/jobs"
    with library.window() as client:
        started = client.post(url, json={"kind": "translate"}).json()
        jid = started["job_id"]
        _until(lambda: library.row(jid).message.startswith("chờ hạn mức"))
        assert client.post(url, json={"kind": "translate"}).json() == {
            "already_running": True,
            "job_id": jid,
        }
    assert library.row(jid).status == "cancelled"
    with library.window() as reopened:
        assert _manager(reopened).running(library.vol) is None and len(sent) == 2
        resumed = reopened.post(url, json={"kind": "translate"}).json()["job_id"]
        _until(lambda: library.row(resumed).status != "running")
        assert library.row(resumed).status == "done"
    # The fixture has five scenes. Only the throttled one needed a second call.
    assert len(sent) == 6 and sent[1] == sent[2] and sent.count(sent[0]) == 1
