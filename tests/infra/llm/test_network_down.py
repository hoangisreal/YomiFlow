"""Losing the network pauses a run with "mất mạng" instead of failing every scene, and the
run resumes cleanly; jobs keep the machine awake."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import openai
import pytest
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import NETWORK_DOWN_SCENES
from yomiflow.infra.llm.errors import ConnectionLostError, NetworkDownError, TransientError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.openai_compat import _mapped_errors
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.infra.system import awake
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.shared.errors import code_of


def _request() -> Any:
    import httpx2

    return httpx2.Request("POST", "https://api.example.invalid/v1/chat/completions")


def test_a_dropped_connection_is_its_own_error() -> None:
    with pytest.raises(ConnectionLostError), _mapped_errors("x"):
        raise openai.APIConnectionError(request=_request())
    # Opened, then cut off: the server was there, so a plain transient error.
    import httpx2

    with pytest.raises(TransientError) as cut, _mapped_errors("x"):
        try:
            raise httpx2.ReadError("reset")
        except httpx2.ReadError as exc:
            raise openai.APIConnectionError(request=_request()) from exc
    assert not isinstance(cut.value, ConnectionLostError)
    for never_opened in (httpx2.ConnectError("refused"), httpx2.ProxyError("403 from proxy")):
        # Refused, or a proxy that would not open the tunnel: the server was not reached.
        with pytest.raises(ConnectionLostError), _mapped_errors("x"):
            try:
                raise never_opened
            except httpx2.HTTPError as exc:
                raise openai.APIConnectionError(request=_request()) from exc
    # A slow answer is not a lost network: it stays a plain transient error.
    with pytest.raises(TransientError) as err, _mapped_errors("x"):
        raise openai.APITimeoutError(request=_request())
    assert not isinstance(err.value, ConnectionLostError)


def _translator(db: Path, responder: Any, **kw: Any) -> Translator:
    runner = LLMRunner(MockProvider(responder=responder), retry=RetryPolicy(sleep=lambda _: None))
    return Translator(db, runner=runner, model="mock-model", concurrency=1, **kw)


def test_the_run_pauses_after_scenes_lose_the_network_then_resumes(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    total = len(repo.list_segments(conn, volume_id=vol))
    asked: list[int] = []

    def offline(_request: LLMRequest) -> str:
        asked.append(1)
        raise ConnectionLostError("mock: connection refused")

    fallback = (LLMRunner(MockProvider(responder=offline)), "other-model")
    with caplog.at_level(logging.WARNING), pytest.raises(NetworkDownError) as err:
        _translator(db, offline, fallback=fallback).translate_volume(vol)
    assert code_of(err.value) == ("network_down", {"scenes": NETWORK_DOWN_SCENES})
    assert "mất mạng" in str(err.value)
    # It stopped instead of failing every scene of the book one by one.
    scenes = len({s.scene_id for s in repo.list_segments(conn, volume_id=vol)})
    assert scenes > NETWORK_DOWN_SCENES
    assert len(asked) <= NETWORK_DOWN_SCENES * RetryPolicy().attempts
    # The refusal fallback was configured: the log must not claim there is none.
    assert "chưa cấu hình model dự phòng" not in caplog.text
    assert "không nhận lúc mất kết nối" in caplog.text

    stats = _translator(db, translator_responder).translate_volume(vol)
    done = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vol)])
    assert len(done) == total and stats.segments_failed == 0


def test_a_job_that_lost_the_network_says_so(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def offline(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise NetworkDownError("mất mạng")

    job_id = JobManager(db).start(vol, "translate", offline)
    conn = connect(db)
    for _ in range(200):
        job = repo.get_job(conn, job_id)
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert (job.status, job.outcome) == ("cancelled", "network_down")


class _FakeInhibitor:
    started = 0
    stopped = 0
    last: ClassVar[list[str]] = []

    def __init__(self, argv: list[str], **_kw: Any) -> None:
        type(self).started += 1
        type(self).last = argv

    def terminate(self) -> None:
        type(self).stopped += 1

    def wait(self, timeout: float | None = None) -> int:
        return 0


def test_keep_awake_holds_one_inhibitor_while_any_job_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(awake, "ENABLED", True)
    monkeypatch.setattr("yomiflow.infra.system.awake.sys.platform", "linux")
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr("yomiflow.infra.system.awake.subprocess.Popen", _FakeInhibitor)
    with awake.keep_awake("job 1"):
        with awake.keep_awake("job 2"):
            assert (_FakeInhibitor.started, _FakeInhibitor.stopped) == (1, 0)
            assert _FakeInhibitor.last[-4:-2] == ["tail", f"--pid={os.getpid()}"]
        assert _FakeInhibitor.stopped == 0  # job 1 still runs
    assert (_FakeInhibitor.started, _FakeInhibitor.stopped) == (1, 1)
    # No inhibitor program on this machine: the job runs anyway.
    monkeypatch.setattr("yomiflow.infra.system.awake.shutil.which", lambda _name: None)
    with awake.keep_awake("job 3"):
        pass


def test_jobs_keep_the_machine_awake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    seen: list[str] = []

    class _Spy:
        def __init__(self, reason: str) -> None:
            self.reason = reason

        def __enter__(self) -> None:
            seen.append(f"on:{self.reason}")

        def __exit__(self, *_exc: object) -> None:
            seen.append("off")

    from yomiflow.interfaces.web.jobs import manager as jobs

    monkeypatch.setattr(jobs, "keep_awake", _Spy)
    job_id = JobManager(db).start(vol, "qa", lambda _p, _c: Outcome("qa", "ok"))
    conn = connect(db)
    for _ in range(200):
        if repo.get_job(conn, job_id).status not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert seen and seen[0].startswith("on:") and seen[-1] == "off"
