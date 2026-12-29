"""What the two API processes share (`serve` and the desktop sidecar): bearer token and shutdown."""

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from yomiflow.interfaces.web.jobs.manager import CLOSE_WAIT_S


class TokenAuth:
    """Plain ASGI so websocket scopes are checked too (BaseHTTPMiddleware skips them)."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self._expected = f"Bearer {token}".encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        got = Headers(scope=scope).get("authorization", "").encode()
        if hmac.compare_digest(got, self._expected):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await WebSocketClose(code=1008)(scope, receive, send)
        else:
            deny = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
            await deny(scope, receive, send)


@asynccontextmanager
async def api_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Stop OPDS and the jobs on clean shutdown for both sidecar and `serve`."""
    try:
        yield
    finally:
        if hasattr(app.state, "jobs"):
            app.state.jobs.stop_all()  # first: a job goes on paying while a download ends
        if hasattr(app.state, "opds_share"):
            app.state.opds_share.stop()
        if hasattr(app.state, "jobs"):
            # Blocks the loop on purpose: no request is left, only jobs storing their last answer.
            app.state.jobs.close(wait=CLOSE_WAIT_S)
