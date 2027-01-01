"""Lifecycle of the desktop sidecar: token on stdin, READY line, bearer auth, exit on stdin EOF."""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.testclient import TestClient
from support.yf_helpers import fixture_volume

from yomiflow.interfaces.sidecar import TAURI_ORIGINS, allowed_origins, create_app

TOKEN = "t" * 64
# CI points this at the frozen PyInstaller build to check the shipped binary keeps the contract.
_FROZEN = os.environ.get("YOMIFLOW_SIDECAR_BIN")
SIDECAR_CMD = [_FROZEN] if _FROZEN else [sys.executable, "-m", "yomiflow.interfaces.sidecar"]


def _get(port: int, path: str, token: str | None, origin: str | None = None) -> tuple[int, str]:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}")
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    if origin is not None:
        req.add_header("Origin", origin)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.headers.get("access-control-allow-origin") or ""
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("access-control-allow-origin") or ""


@pytest.fixture
def sidecar() -> Iterator[tuple[subprocess.Popen[str], int]]:
    proc = subprocess.Popen(
        SIDECAR_CMD,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdin is not None and proc.stdout is not None
    proc.stdin.write(TOKEN + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline().split()
    assert line[0] == "READY", line
    try:
        yield proc, int(line[1])
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=10)


def test_health_requires_token(sidecar: tuple[subprocess.Popen[str], int]) -> None:
    _, port = sidecar
    assert _get(port, "/api/v1/health", TOKEN)[0] == 200
    assert _get(port, "/api/v1/health", None)[0] == 401
    assert _get(port, "/api/v1/health", "wrong")[0] == 401
    # Every path is behind the token, including unknown ones and the OpenAPI docs.
    assert _get(port, "/docs", None)[0] == 401
    assert _get(port, "/nope", None)[0] == 401
    if _FROZEN:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/settings/review",
            headers={"Authorization": f"Bearer {TOKEN}"},
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            assert json.load(response)["core_v2_available"] is True


def test_cors_only_for_tauri_origin(sidecar: tuple[subprocess.Popen[str], int]) -> None:
    _, port = sidecar
    assert _get(port, "/api/v1/health", TOKEN, "tauri://localhost")[1] == "tauri://localhost"
    assert _get(port, "/api/v1/health", TOKEN, "http://evil.example")[1] == ""


@pytest.mark.parametrize(
    ("dev_origin", "extra"),
    [
        (None, []),
        ("http://localhost:5173", ["http://localhost:5173"]),
        ("http://127.0.0.1:1420", ["http://127.0.0.1:1420"]),
        # Only a loopback page over plain http with a port: never a remote or wildcard origin.
        ("http://evil.example:5173", []),
        ("https://localhost:5173", []),
        ("http://localhost", []),
        ("*", []),
    ],
)
def test_dev_origin_extends_cors_only_for_loopback(
    dev_origin: str | None, extra: list[str]
) -> None:
    assert allowed_origins(dev_origin) == [*TAURI_ORIGINS, *extra]


def test_cors_allows_the_vite_page_under_tauri_dev() -> None:
    # `tauri dev` loads the page from devUrl, not tauri://localhost; the debug shell passes that
    # origin in YOMIFLOW_DEV_ORIGIN, otherwise every fetch fails ("Load failed" in WebKitGTK).
    proc = subprocess.Popen(
        SIDECAR_CMD,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "YOMIFLOW_DEV_ORIGIN": "http://localhost:5173"},
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(TOKEN + "\n")
        proc.stdin.flush()
        port = int(proc.stdout.readline().split()[1])
        origin = "http://localhost:5173"
        assert _get(port, "/api/v1/health", TOKEN, origin) == (200, origin)
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_exits_when_stdin_closes(sidecar: tuple[subprocess.Popen[str], int]) -> None:
    proc, _ = sidecar
    assert proc.stdin is not None
    proc.stdin.close()
    deadline = time.monotonic() + 10
    while proc.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert proc.poll() == 0


def test_a_call_unanswered_when_the_app_closes_leaves_its_row(tmp_path: Path) -> None:
    """The vendor bills it. The shell kills the sidecar 5 seconds after closing its stdin."""
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.config import Settings

    asked, done = threading.Event(), threading.Event()

    class Model(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            asked.set()
            done.wait(20)

        def log_message(self, format: str, *args: object) -> None: ...

    model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    made, conn, vol = fixture_volume(tmp_path)
    conn.close()
    made.rename(settings.db_path)
    config = tmp_path / "config.toml"
    config.write_text(
        '[models]\nprescan_map = "fake:m"\nprescan_reduce = "fake:m"\n'
        f'[providers.fake]\nbase_url = "http://127.0.0.1:{model.server_port}/v1"\n'
        "requires_key = false\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")} | {
        "YOMIFLOW_DATA_DIR": str(settings.data_dir),
        "YOMIFLOW_CONFIG": str(config),
        "XDG_CONFIG_HOME": str(tmp_path),
    }
    pipe = subprocess.PIPE
    proc = subprocess.Popen(SIDECAR_CMD, stdin=pipe, stdout=pipe, text=True, env=env)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write(TOKEN + "\n")
        proc.stdin.flush()
        port = int(proc.stdout.readline().split()[1])
        start = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/v1/volumes/{vol}/jobs",
            data=json.dumps({"kind": "prescan"}).encode(),
            headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
        )
        urllib.request.urlopen(start, timeout=10).close()
        assert asked.wait(20)
        closed = time.monotonic()
        proc.stdin.close()
        assert proc.wait(10) == 0
        assert time.monotonic() - closed < 5
    finally:
        done.set()
        proc.kill()
        proc.wait(10)
        model.shutdown()
        model.server_close()
    with open_db(settings.db_path) as conn:
        rows = conn.execute("SELECT volume_id, error_code FROM llm_call").fetchall()
    assert [tuple(r) for r in rows] == [(vol, "llm_unanswered")]


def test_writes_a_log_file_in_the_data_dir(tmp_path: Path) -> None:
    # The desktop shell has no console: without a file, a backend error leaves no trace.
    data = tmp_path / "data"
    env = {**os.environ, "YOMIFLOW_DATA_DIR": str(data), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    done = subprocess.run(
        SIDECAR_CMD, input=TOKEN + "\n", capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode == 0, done.stderr
    text = (data / "logs" / "desktop.log").read_text(encoding="utf-8")
    assert "sidecar ready" in text and TOKEN not in text


def test_a_failed_start_is_written_to_the_log(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "yomiflow.db").write_bytes(b"not a database" * 100)
    env = {**os.environ, "YOMIFLOW_DATA_DIR": str(data), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}
    done = subprocess.run(
        SIDECAR_CMD, input=TOKEN + "\n", capture_output=True, text=True, env=env, timeout=60
    )
    assert done.returncode != 0
    text = (data / "logs" / "desktop.log").read_text(encoding="utf-8")
    assert "Traceback" in text


def test_websocket_needs_the_token_too() -> None:
    # BaseHTTPMiddleware skips websocket scopes; a future progress socket must stay guarded.
    app = create_app(TOKEN)

    @app.websocket("/api/v1/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        await sock.send_text("hi")
        await sock.close()

    client = TestClient(app)
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/v1/ws") as conn,
    ):
        conn.receive_text()
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with client.websocket_connect("/api/v1/ws", headers=headers) as conn:
        assert conn.receive_text() == "hi"


def test_the_token_does_not_replace_the_host_and_origin_checks(tmp_path: Path) -> None:
    # Test report 2026-12-15: with a valid token the sidecar answered 200 to a foreign Host
    # (DNS rebinding) and to a write from a foreign Origin, unlike README promises.
    from yomiflow.usecases.config import Settings

    app = create_app(TOKEN, settings=Settings(data_dir=tmp_path / "d"))
    auth = {"Authorization": f"Bearer {TOKEN}"}
    local = TestClient(app, base_url="http://127.0.0.1:5000")
    assert local.get("/api/v1/health", headers=auth).status_code == 200
    evil_host = TestClient(app, base_url="http://evil.example.com")
    assert evil_host.get("/api/v1/health", headers=auth).status_code == 403
    evil = {**auth, "Origin": "https://evil.example"}
    assert local.post("/api/v1/jobs/1/stop", headers=evil).status_code == 403
    webview = {**auth, "Origin": TAURI_ORIGINS[0]}
    assert local.post("/api/v1/jobs/1/stop", headers=webview).status_code != 403


def test_rejects_short_token() -> None:
    proc = subprocess.run(
        SIDECAR_CMD,
        input="short\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 2
    assert "READY" not in proc.stdout


def test_lifespan_closes_jobs_lock(tmp_path: Path) -> None:
    from yomiflow.usecases.config import Settings

    app = create_app(TOKEN, settings=Settings(data_dir=tmp_path / "d"))
    with TestClient(app, base_url="http://127.0.0.1:5000") as client:
        r = client.get("/api/v1/health", headers={"Authorization": f"Bearer {TOKEN}"})
        assert r.status_code == 200
        assert not app.state.jobs._owner.closed
    assert app.state.jobs._owner.closed


def test_an_unexpected_crash_answers_with_a_reference_the_app_can_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from yomiflow.usecases.config import Settings

    app = create_app(TOKEN, settings=Settings(data_dir=tmp_path / "d"))

    def boom() -> None:
        raise ValueError("input_value='một câu của sách'")  # as pydantic quotes its input

    app.add_api_route("/api/v1/boom", boom)
    client = TestClient(app, base_url="http://127.0.0.1")
    headers = {"Authorization": f"Bearer {TOKEN}", "Origin": TAURI_ORIGINS[0]}
    answer = client.get("/api/v1/boom", headers=headers)
    assert answer.status_code == 500
    body = answer.json()
    assert body["code"] == "internal_error" and body["params"]["reason"] == "ValueError"
    assert "của sách" not in body["detail"]
    assert body["params"]["ref"] in caplog.text and "Traceback" in caplog.text
    # Without the CORS header the WebView hides the answer and the app says "cannot connect".
    assert answer.headers["access-control-allow-origin"] == TAURI_ORIGINS[0]
