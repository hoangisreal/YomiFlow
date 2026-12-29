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
from fastapi.middleware.cors import CORSMiddleware

from yomiflow import __version__
from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.interfaces.web import api_v1
from yomiflow.interfaces.web.auth import TokenAuth, api_lifespan
from yomiflow.interfaces.web.guards import install_loopback_guard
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
# Grace period for a clean uvicorn shutdown before we force the exit.
EXIT_GRACE_S = 5.0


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
    app = FastAPI(title="YomiFlow", version=__version__, lifespan=api_lifespan)
    settings = settings or Settings.load()
    settings.ensure_dirs()
    jobs = JobManager(settings.db_path)
    app.state.jobs = jobs
    api_v1.install(app, settings, jobs)
    app.add_middleware(TokenAuth, token=token)
    # Added last = outermost: CORS preflight (no Authorization header) is answered before auth,
    # and 401 responses still carry CORS headers so the WebView can read the status.
    allowed = origins or TAURI_ORIGINS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed,
        allow_methods=["*"],
        allow_headers=["Authorization", "Content-Type"],
    )
    # Outermost: the token does not replace the Host and Origin checks (README promises both).
    install_loopback_guard(app, allowed)
    return app


def _watch_stdin(server: uvicorn.Server, jobs: JobManager) -> None:
    # Blocks until the shell closes its end of the pipe (normal quit or crash).
    for _ in sys.stdin:
        pass
    logger.info("stdin closed; shutting down")
    jobs.stop_all()  # at once: a job would go on paying while the server says goodbye
    server.should_exit = True
    timer = threading.Timer(EXIT_GRACE_S, os._exit, args=(0,))
    timer.daemon = True
    timer.start()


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
        app.state.jobs.close()


if __name__ == "__main__":
    sys.exit(main())
