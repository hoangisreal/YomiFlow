"""The local HTTP API for ``yomiflow serve``: ``/api/v1`` + SSE behind loopback-only guards.

The desktop shell runs the same routes through ``yomiflow.interfaces.sidecar``; ``serve`` exists for
scripting and for developing the React app in a plain browser (``--origin`` + the printed
token). The HTMX pages that used to live here were removed before the public release
(decision 2026-12-13): the desktop app replaced them.

Guards, outermost first: Host must be a loopback name (DNS rebinding), a state-changing request
from a foreign Origin/Referer is refused (CSRF: a form or multipart POST needs no preflight),
and with a token every request needs ``Authorization: Bearer <token>`` (other local processes).
"""

import logging
from collections.abc import Iterable

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from yomiflow import __version__
from yomiflow.interfaces.web import api_v1
from yomiflow.interfaces.web.auth import TokenAuth, api_lifespan
from yomiflow.interfaces.web.guards import install_loopback_guard
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases.config import Settings

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    *,
    access_token: str | None = None,
    origins: Iterable[str] = (),
) -> FastAPI:
    """The API app. ``serve`` always passes a token; tests may omit it. Loopback names only:
    there is deliberately no way to widen the Host allow-list."""
    if access_token == "":  # it would let in every program that sends "Bearer "
        raise ValueError("an API token must not be empty")
    settings = settings or Settings.load()
    settings.ensure_dirs()
    app = FastAPI(title="YomiFlow", version=__version__, lifespan=api_lifespan)
    cors = frozenset(origins)
    jobs = JobManager(settings.db_path)
    app.state.settings = settings
    app.state.jobs = jobs
    api_v1.install(app, settings, jobs)
    if access_token is not None:
        app.add_middleware(TokenAuth, token=access_token)
    if cors:
        # Outside TokenAuth: a preflight carries no Authorization header, and a 401 still carries
        # the CORS headers, so that the page can read the status.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=sorted(cors),
            allow_methods=["*"],
            allow_headers=["Authorization", "Content-Type"],
        )

    # Outermost: the token does not replace the Host and Origin checks (README promises both).
    install_loopback_guard(app, cors)
    return app
