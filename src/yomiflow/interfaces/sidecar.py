"""Desktop sidecar: the HTTP API process the Tauri shell starts and owns.

Contract with the shell (ADR-0011):
- The shell writes a random token as the first stdin line. It never travels on argv, where
  other local users could read it from the process list.
- We bind 127.0.0.1 on a free port and print ``READY <port>`` on stdout.
- Every request needs ``Authorization: Bearer <token>``: loopback plus Origin checks cannot tell
  our WebView from any other local process (DNS rebinding, other apps), only the token can.
- When stdin reaches EOF the shell is gone (closed or crashed), so we exit: no orphan server.
"""

import logging
import os
import re
import socket
import sys
import threading

import uvicorn
from fastapi import FastAPI

from yomiflow import __version__
from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.infra.llm.runtime import record_unanswered
from yomiflow.interfaces.web import app as web_app
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases import services
from yomiflow.usecases.config import ConfigError, Settings
from yomiflow.usecases.file_log import add_file_log

logger = logging.getLogger(__name__)

MIN_TOKEN_LEN = 32
# WebView origins: tauri://localhost (macOS/Linux) and http(s)://tauri.localhost (Windows).
TAURI_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"]
# `tauri dev` serves the page from devUrl (Vite) instead; the debug shell names that origin in
# YOMIFLOW_DEV_ORIGIN. Only a loopback http origin is accepted: CORS is not the guard (the token
# is), but a stray env var must not open the API to a remote page either.
DEV_ORIGIN_ENV = "YOMIFLOW_DEV_ORIGIN"
LOOPBACK_ORIGIN = re.compile(r"http://(localhost|127\.0\.0\.1):\d{1,5}")
# Grace period for a clean uvicorn shutdown and the last answers before we force the exit. The
# shell kills the process 5 seconds after closing stdin (SHUTDOWN_GRACE in sidecar.rs).
EXIT_GRACE_S = 4.0
RECORD_WAIT_S = 0.7  # for writing down what is still unanswered then; the database may be busy


def allowed_origins(dev_origin: str | None) -> list[str]:
    """WebView origins for CORS, plus the dev server's when it is a loopback http origin."""
    if dev_origin and LOOPBACK_ORIGIN.fullmatch(dev_origin):
        return [*TAURI_ORIGINS, dev_origin]
    if dev_origin:
        logger.warning("bỏ qua %s=%r: không phải origin http loopback", DEV_ORIGIN_ENV, dev_origin)
    return list(TAURI_ORIGINS)


def create_app(
    token: str, origins: list[str] | None = None, settings: Settings | None = None
) -> FastAPI:
    """The app of ``serve`` for the shell: always behind a token, open to the WebView's origins."""
    return web_app.create_app(settings, access_token=token, origins=origins or TAURI_ORIGINS)


def _watch_stdin(server: uvicorn.Server, jobs: JobManager) -> None:
    # Blocks until the shell closes its end of the pipe (normal quit or crash).
    for _ in sys.stdin:
        pass
    logger.info("stdin closed; shutting down")
    jobs.stop_all()  # at once: a job would go on paying while the server says goodbye
    server.should_exit = True
    timer = threading.Timer(EXIT_GRACE_S, _force_exit)
    timer.daemon = True
    timer.start()


def _force_exit() -> None:
    writer = threading.Thread(target=record_unanswered, daemon=True)
    writer.start()
    writer.join(RECORD_WAIT_S)
    os._exit(0)


def main() -> int:
    if sys.stderr is None:
        # Windows GUI shell launched without a console hands us no stderr handle.
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    install_log_redaction()
    token = sys.stdin.readline().strip()
    if len(token) < MIN_TOKEN_LEN:
        print(f"lỗi: token qua stdin phải dài ít nhất {MIN_TOKEN_LEN} ký tự", file=sys.stderr)
        return 2
    try:
        settings = Settings.load()
    except ConfigError as exc:
        print(f"lỗi cấu hình: {exc}", file=sys.stderr)
        return 2
    # The shell keeps only the last stderr lines, for a failed start: a file is what stays. Its
    # own name: two processes cannot rotate one file on Windows, and the CLI may run alongside.
    try:
        add_file_log(settings, "desktop.log")
    except OSError as exc:
        logger.warning("không ghi được tệp nhật ký: %s", exc)
    try:
        _serve(token, settings)
    except Exception:
        logger.exception("sidecar failed")
        raise
    return 0


def _serve(token: str, settings: Settings) -> None:
    # No password prompt: a sidecar has no terminal; the UI unlocks the vault via the API.
    services.init_secret_store(ask_password=None)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    # Listen before READY so early health checks queue in the backlog instead of being refused.
    sock.listen(128)
    port = sock.getsockname()[1]
    # log_config=None: uvicorn adds no handlers of its own, so its records (500 tracebacks
    # included) reach the root handler that install_log_redaction() filtered above.
    app = create_app(
        token, origins=allowed_origins(os.environ.get(DEV_ORIGIN_ENV)), settings=settings
    )
    config = uvicorn.Config(
        app,
        log_level="warning",
        log_config=None,
        # An open /api/v1/events stream never ends by itself; without a cap every quit would
        # sit out the EXIT_GRACE_S timer and end in os._exit.
        timeout_graceful_shutdown=1,
    )
    server = uvicorn.Server(config)
    threading.Thread(target=_watch_stdin, args=(server, app.state.jobs), daemon=True).start()
    logger.info("sidecar ready: version %s, port %d", __version__, port)
    print(f"READY {port}", flush=True)
    try:
        server.run(sockets=[sock])
    finally:
        app.state.opds_share.stop()
        # An answer may still come before the timer ends the process.
        app.state.jobs.close(wait=EXIT_GRACE_S)


if __name__ == "__main__":
    sys.exit(main())
