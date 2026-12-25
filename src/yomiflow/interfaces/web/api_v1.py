"""JSON API v1 shared by the desktop sidecar and ``yomiflow serve`` (ADR-0011).

Routes stay thin: every rule lives in ``services``. Secrets are write-only (ADR-0010): a
key is accepted by ``PUT .../secret`` and never sent back, only ``{configured, source, last4}``.
Status codes: 404 unknown id · 409 not possible in the current state · 423 vault locked ·
403 wrong master password · 429 an unlock is already running · 503 secret store failure.
"""

from fastapi import APIRouter, FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from yomiflow.interfaces.web.errors import CatchCrash, on_http_error, on_validation_error
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.opds import OpdsShare
from yomiflow.interfaces.web.routes import (
    app_settings,
    checks,
    events,
    export,
    imports,
    jobs,
    library,
    notebook,
    segments,
    volumes,
)
from yomiflow.interfaces.web.uploads import UploadLimit
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


def router(settings: Settings, manager: JobManager, sharing: OpdsShare | None = None) -> APIRouter:
    r = APIRouter(prefix="/api/v1", tags=["v1"])
    share = sharing or OpdsShare(settings.out_dir, settings.opds_port)
    # First match wins and the snapshot follows this order: keep it.
    library.add_routes(r, settings, manager)
    imports.add_routes(r, settings)
    volumes.add_routes(r, settings, manager)
    jobs.add_routes(r, settings, manager)
    notebook.add_routes(r, settings)
    segments.add_routes(r, settings)
    checks.add_routes(r, settings, manager)
    export.add_routes(r, settings, manager)
    events.add_routes(r, settings, manager)
    app_settings.add_routes(r, settings, manager, share)
    return r


def install(app: FastAPI, settings: Settings, manager: JobManager) -> None:
    """Mount the v1 routes and their error handling on ``serve`` or the sidecar."""
    # Kept on the app so `serve` stops sharing when it shuts down.
    app.state.opds_share = OpdsShare(settings.out_dir, settings.opds_port)
    services.sweep_incoming(settings)
    app.include_router(router(settings, manager, app.state.opds_share))
    app.add_exception_handler(RequestValidationError, on_validation_error)
    app.add_exception_handler(StarletteHTTPException, on_http_error)
    app.add_middleware(CatchCrash)  # first, so innermost: its answer passes every other one
    app.add_middleware(UploadLimit)
