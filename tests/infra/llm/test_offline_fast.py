"""Offline, a run says so within seconds instead of sitting silent through the whole retry
backoff (~40 s in the 0.1.0 trial report, 2026-12-18), while a slow or busy server that does
answer keeps every retry it had."""

from __future__ import annotations

import contextlib
import http.server
import json
import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import openai
import pytest
from support.yf_helpers import fixture_volume

from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    RateLimitError,
    RequestRejectedError,
    TransientError,
    llm_error_code,
)
from yomiflow.infra.llm.gate import AdaptiveGate
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider, _mapped_errors
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner, Retrying, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.usecases.services import RetryNotice


def _ask() -> LLMRequest:
    return LLMRequest(model="m", messages=(Message(role="user", content="hi"),))


class _Waits:
    """A RetryPolicy sleep that records the waits instead of sleeping."""

    def __init__(self) -> None:
        self.waits: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.waits.append(seconds)


def _runner(responder: Any, waits: _Waits, seen: list[Retrying | None]) -> LLMRunner:
    return LLMRunner(
        MockProvider(responder=responder), retry=RetryPolicy(sleep=waits), on_retry=seen.append
    )


def test_a_runner_that_never_reached_its_server_gives_up_in_seconds() -> None:
    calls: list[int] = []

    def offline(_r: LLMRequest) -> str:
        calls.append(1)
        raise ConnectionLostError("không kết nối được tới mock")

    waits, seen = _Waits(), list[Retrying | None]()
    runner = _runner(offline, waits, seen)
    with pytest.raises(ConnectionLostError):
        runner.complete(_ask(), purpose="test")
    assert len(calls) == RetryPolicy().unreached_attempts == 3
    assert sum(waits.waits) <= 3.0  # was up to ~62 s of backoff (6 attempts, base 2 s)
    # The job hears about each wait before it starts, so the screen changes at once.
    assert [(r.attempt, r.attempts, r.lost) for r in seen if r] == [(1, 3, True), (2, 3, True)]
    assert runner.offline
    # Known offline: the next scene or chapter tries once instead of waiting again.
    calls.clear()
    with pytest.raises(ConnectionLostError):
        runner.complete(_ask(), purpose="test")
    assert len(calls) == 1


def test_after_one_answer_a_lost_connection_gets_the_full_backoff() -> None:
    # A blip mid-run must not fail a scene that a few more seconds would have saved.
    state = {"calls": 0}

    def flaky(_r: LLMRequest) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            return "ok"
        raise ConnectionLostError("mất kết nối")

    waits, seen = _Waits(), list[Retrying | None]()
    runner = _runner(flaky, waits, seen)
    assert runner.complete(_ask(), purpose="test").text == "ok"
    with pytest.raises(ConnectionLostError):
        runner.complete(_ask(), purpose="test")
    assert state["calls"] == 1 + RetryPolicy().attempts
    assert not runner.offline


def test_a_slow_or_busy_server_keeps_every_retry() -> None:
    calls: list[int] = []

    def slow(_r: LLMRequest) -> str:
        calls.append(1)
        raise TransientError("mock: máy chủ trả lời chậm")

    waits, seen = _Waits(), list[Retrying | None]()
    with pytest.raises(TransientError):
        _runner(slow, waits, seen).complete(_ask(), purpose="test")
    assert len(calls) == RetryPolicy().attempts == 6
    retries = seen[:-1]
    assert all(r is not None and not r.lost for r in retries) and len(retries) == 5
    assert seen[-1] is None  # gave up: the retry line is taken back


def test_a_retry_that_gets_through_clears_the_notice() -> None:
    state = {"calls": 0}

    def once_lost(_r: LLMRequest) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise ConnectionLostError("mất kết nối")
        return "ok"

    waits, seen = _Waits(), list[Retrying | None]()
    runner = _runner(once_lost, waits, seen)
    assert runner.complete(_ask(), purpose="test").text == "ok"
    assert seen[-1] is None and runner.reached and not runner.offline


def test_a_broken_progress_callback_never_fails_the_call() -> None:
    state = {"calls": 0}

    def once_lost(_r: LLMRequest) -> str:
        state["calls"] += 1
        if state["calls"] == 1:
            raise ConnectionLostError("mất kết nối")
        return "ok"

    def boom(_r: Retrying | None) -> None:
        raise RuntimeError("ui gone")

    runner = LLMRunner(
        MockProvider(responder=once_lost), retry=RetryPolicy(sleep=_Waits()), on_retry=boom
    )
    assert runner.complete(_ask(), purpose="test").text == "ok"


def _request() -> Any:
    import httpx2

    return httpx2.Request("POST", "https://api.example.invalid/v1/chat/completions")


def test_a_connect_timeout_is_a_lost_connection_but_a_read_timeout_is_not() -> None:
    import httpx2

    def timed_out(cause: Exception) -> None:
        try:
            raise cause
        except Exception as exc:
            raise openai.APITimeoutError(request=_request()) from exc

    with pytest.raises(ConnectionLostError) as lost, _mapped_errors("deepseek"):
        timed_out(httpx2.ConnectTimeout("connect timed out"))
    assert str(lost.value).startswith("không kết nối được tới deepseek")
    with pytest.raises(TransientError) as slow, _mapped_errors("deepseek"):
        timed_out(httpx2.ReadTimeout("read timed out"))
    assert not isinstance(slow.value, ConnectionLostError)
    assert "trả lời chậm" in str(slow.value)


def test_the_app_gets_its_own_code_for_no_connection() -> None:
    from support.paths import REPO_ROOT

    assert llm_error_code(ConnectionLostError("x")) == "llm_offline"
    assert llm_error_code(TransientError("x")) == "llm_unavailable"
    for lang in ("vi", "en"):
        strings = REPO_ROOT / f"desktop/app/src/locales/{lang}.ts"
        assert strings.read_text(encoding="utf-8").count("    llm_offline:") == 1


def test_the_notice_shows_a_retry_then_puts_the_last_line_back() -> None:
    # As in pipeline.py: the notice wraps the step's own report, which adds "1/5 Đọc trước: ".
    lines: list[tuple[float, str]] = []

    def step(frac: float, detail: str) -> None:
        lines.append((frac, f"1/5 Đọc trước: {detail}"))

    notice = RetryNotice(step)
    notice(Retrying(attempt=1, attempts=3, wait_s=0.7, lost=True))
    notice(None)  # before any report: back to the step's "bắt đầu", never an empty line
    notice.report(0.4, "map 2/10")
    notice(Retrying(attempt=4, attempts=6, wait_s=3.0, lost=False))
    notice(None)
    notice(None)  # a second worker's success: nothing to put back
    assert lines == [
        (0.0, "1/5 Đọc trước: mất kết nối tới model, thử lại lần 2/3"),
        (0.0, "1/5 Đọc trước: bắt đầu"),
        (0.4, "1/5 Đọc trước: map 2/10"),
        (0.4, "1/5 Đọc trước: model bận, thử lại lần 5/6"),
        (0.4, "1/5 Đọc trước: map 2/10"),
    ]
    RetryNotice(None)(Retrying(1, 3, 1.0, True))  # no job listening: nothing to do


def test_an_offline_prescan_says_so_in_seconds(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    calls: list[int] = []

    def offline(_r: LLMRequest) -> str:
        calls.append(1)
        raise ConnectionLostError("không kết nối được tới mock")

    lines: list[str] = []
    notice = RetryNotice(lambda _f, msg: lines.append(msg))
    waits = _Waits()
    runner = LLMRunner(MockProvider(responder=offline), retry=RetryPolicy(sleep=waits))
    runner.on_retry = notice
    with pytest.raises(ConnectionLostError) as err:
        run_prescan(
            db,
            vol,
            map_runner=runner,
            map_model="m",
            reduce_runner=runner,
            reduce_model="r",
            concurrency=1,
            progress=notice.report,
        )
    # Its own kind, so the app says "check the network" (not an English line with a class name).
    assert llm_error_code(err.value) == "llm_offline"
    assert any("mất kết nối tới model, thử lại lần 2/3" in line for line in lines)
    assert sum(waits.waits) <= 3.0
    # Then one try per remaining call (cast list, chapters), not the whole retry each.
    chapters = len(repo.list_chapters(connect(db), vol))
    assert len(calls) <= RetryPolicy().unreached_attempts + chapters


def test_an_offline_job_ends_with_the_no_connection_code(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def offline(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise ConnectionLostError("không kết nối được tới deepseek: mất mạng")

    job_id = JobManager(db).start(vol, "prescan", offline)
    conn = connect(db)
    for _ in range(200):
        job = repo.get_job(conn, job_id)
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert (job.status, job.outcome) == ("failed", "llm_error")
    assert job.outcome_data["error_code"] == "llm_offline"


# Real HTTP on the loopback interface (never the network): the provider, the SDK's own
# timeouts and our retry layer together, as a user's machine runs them.


def _closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _profile(port: int, **fields: Any) -> ProviderProfile:
    return ProviderProfile(
        name="t-offline", base_url=f"http://127.0.0.1:{port}/v1", requires_key=False, **fields
    )


def test_a_refused_connection_fails_in_seconds_end_to_end() -> None:
    runner = LLMRunner(OpenAICompatProvider(_profile(_closed_port())))  # real sleeps
    started = time.monotonic()
    with pytest.raises(ConnectionLostError) as err:
        runner.complete(_ask(), purpose="test")
    elapsed = time.monotonic() - started
    # 3 tries and ≤3 s of waits; was ~40 s. Windows answers a closed loopback port only
    # after ~2 s of SYN retries per try, so it gets more room there.
    limit = 15.0 if sys.platform == "win32" else 6.0
    assert elapsed < limit, elapsed
    assert str(err.value).startswith("không kết nối được tới t-offline")
    assert "Error" not in str(err.value)


class _SlowHandler(http.server.BaseHTTPRequestHandler):
    delay = 0.0

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        time.sleep(self.delay)
        body = json.dumps(
            {
                "id": "x",
                "object": "chat.completion",
                "created": 0,
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "chậm mà chắc"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }
        ).encode()
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except BrokenPipeError, ConnectionResetError:
            pass  # the client gave up first (the read-timeout test)

    def log_message(self, *_a: object) -> None:
        pass


@pytest.fixture
def slow_server() -> Iterator[tuple[int, type[_SlowHandler]]]:
    handler = type("Handler", (_SlowHandler,), {})
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1]), handler
    finally:
        server.shutdown()
        server.server_close()


def test_a_slow_but_working_server_still_answers(
    slow_server: tuple[int, type[_SlowHandler]],
) -> None:
    port, handler = slow_server
    handler.delay = 1.5  # far slower than a connect, well inside the read timeout
    seen: list[Retrying | None] = []
    runner = LLMRunner(OpenAICompatProvider(_profile(port)), on_retry=seen.append)
    assert runner.complete(_ask(), purpose="test").text == "chậm mà chắc"
    assert seen == []  # no retry, no "can't connect" on the screen


def test_a_server_slower_than_the_read_timeout_keeps_the_full_retries(
    slow_server: tuple[int, type[_SlowHandler]],
) -> None:
    port, handler = slow_server
    handler.delay = 2.0
    seen: list[Retrying | None] = []
    runner = LLMRunner(
        # Below the 30 s a config may set: a test cannot wait that long.
        OpenAICompatProvider(_profile(port).model_copy(update={"timeout_s": 1})),
        retry=RetryPolicy(attempts=3, sleep=lambda _s: None),
        on_retry=seen.append,
    )
    with pytest.raises(TransientError) as err:
        runner.complete(_ask(), purpose="test")
    assert not isinstance(err.value, ConnectionLostError)
    assert [(r.attempts, r.lost) for r in seen if r] == [(3, False), (3, False)]
    assert not runner.offline


def test_a_server_that_drops_the_connection_is_busy_not_gone() -> None:
    # It accepted the connection, so it is there: the full retries, never "offline" (review
    # finding: the SDK raises the same APIConnectionError for a reply cut off midway).
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    port = int(listener.getsockname()[1])
    stop = threading.Event()

    def hang_up() -> None:
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except TimeoutError:
                continue
            conn.recv(65536)
            conn.close()  # no reply at all

    thread = threading.Thread(target=hang_up, daemon=True)
    thread.start()
    seen: list[Retrying | None] = []
    try:
        runner = LLMRunner(
            OpenAICompatProvider(_profile(port)),
            retry=RetryPolicy(attempts=4, sleep=lambda _s: None),
            on_retry=seen.append,
        )
        with pytest.raises(TransientError) as err:
            runner.complete(_ask(), purpose="test")
    finally:
        stop.set()
        thread.join()
        listener.close()
    assert not isinstance(err.value, ConnectionLostError)
    assert [(r.attempts, r.lost) for r in seen if r] == [(4, False)] * 3
    assert runner.reached and not runner.offline


def test_a_call_that_gives_up_takes_its_retry_line_back() -> None:
    def offline(_r: LLMRequest) -> str:
        raise ConnectionLostError("không kết nối được tới mock")

    waits, seen = _Waits(), list[Retrying | None]()
    with pytest.raises(ConnectionLostError):
        _runner(offline, waits, seen).complete(_ask(), purpose="test")
    # The screen must not keep saying "trying again 3/3" after the call has stopped trying.
    assert seen[-1] is None


def test_the_unreached_limit_never_exceeds_the_policy() -> None:
    calls: list[int] = []

    def offline(_r: LLMRequest) -> str:
        calls.append(1)
        raise ConnectionLostError("không kết nối được tới mock")

    runner = LLMRunner(MockProvider(responder=offline), retry=RetryPolicy(attempts=1))
    with pytest.raises(ConnectionLostError):
        runner.complete(_ask(), purpose="test")
    assert calls == [1]  # attempts=1 turns retries off, offline or not


def test_an_error_status_counts_as_reaching_the_server() -> None:
    answers: list[Exception] = [
        RequestRejectedError("mock từ chối yêu cầu (HTTP 400)"),
        ConnectionLostError("không kết nối được tới mock"),
    ]

    def flaky(_r: LLMRequest) -> str:
        raise answers.pop(0) if answers else ConnectionLostError("không kết nối được tới mock")

    waits, seen = _Waits(), list[Retrying | None]()
    runner = _runner(flaky, waits, seen)
    with pytest.raises(RequestRejectedError):
        runner.complete(_ask(), purpose="test")
    assert runner.reached
    # The server answered a moment ago: a lost connection now is a blip, not "offline".
    with pytest.raises(ConnectionLostError):
        runner.complete(_ask(), purpose="test")
    assert not runner.offline
    assert next(r.attempts for r in seen if r) == RetryPolicy().attempts


# Only Linux drops SYNs to a listener with a full backlog; macOS and Windows complete or refuse
# the connection, so there is no hanging connect to time. The hook itself is tested everywhere.
@pytest.mark.skipif(sys.platform != "linux", reason="needs Linux's full-backlog SYN drop")
def test_gemini_caps_the_connect_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    from google import genai
    from google.genai import types

    from yomiflow.infra.llm import gemini

    monkeypatch.setattr(gemini, "CONNECT_TIMEOUT_S", 1.0)
    # A loopback listener whose backlog is full drops new SYNs: a connect that never answers,
    # like a network that swallows packets, without leaving the machine.
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(0)
        port = srv.getsockname()[1]
        fill = []
        for _ in range(4):
            c = socket.socket()
            c.setblocking(False)
            with contextlib.suppress(BlockingIOError):
                c.connect(("127.0.0.1", port))
            fill.append(c)
        time.sleep(0.2)
        client = genai.Client(
            api_key="t" * 30,
            http_options=types.HttpOptions(
                base_url=f"http://127.0.0.1:{port}",
                timeout=20_000,  # the whole request; the connect cap must end it first
                client_args={
                    "event_hooks": {"request": [gemini._short_connect]},
                    "trust_env": False,
                },
            ),
        )
        started = time.monotonic()
        try:
            with pytest.raises(ConnectionLostError):
                gemini.GeminiProvider(client=client).complete(_ask())
        finally:
            for c in fill:
                c.close()
    assert time.monotonic() - started < 10.0  # capped at 1 s; the request timeout is 20 s


def test_gemini_connect_hook_only_shortens_the_connect_phase() -> None:
    from yomiflow.infra.llm import gemini

    class _Req:
        def __init__(self, timeout: Any) -> None:
            self.extensions = {"timeout": timeout}

    long = _Req({"connect": 300.0, "read": 300.0, "write": 300.0, "pool": 300.0})
    gemini._short_connect(long)
    assert long.extensions["timeout"] == {
        "connect": gemini.CONNECT_TIMEOUT_S,
        "read": 300.0,
        "write": 300.0,
        "pool": 300.0,
    }
    short = _Req({"connect": 2.0, "read": 300.0, "write": 300.0, "pool": 300.0})
    gemini._short_connect(short)
    assert short.extensions["timeout"]["connect"] == 2.0


def test_native_limit_reacts_to_429_even_when_retry_succeeds() -> None:
    gate = AdaptiveGate(4)
    provider = MockProvider([RateLimitError("429"), "ok", "ok", "ok", "ok"])
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=_Waits()))
    assert runner.complete(_ask(), purpose="translate.scene", gate=gate).text == "ok"
    assert gate.limit == 2
    for _ in range(3):
        runner.complete(_ask(), purpose="translate.scene", gate=gate)
    assert gate.limit == 3
