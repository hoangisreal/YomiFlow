"""Loopback guards shared by ``yomiflow serve`` (web/app.py) and the desktop sidecar.

Host must be a loopback name (DNS rebinding), and a state-changing request from a foreign
Origin/Referer is refused (CSRF: a form or multipart POST needs no preflight). The bearer
token comes on top of these, not instead of them: the test report of 2026-12-15 found the
sidecar answering 200 to ``Host: evil.example.com`` and to a foreign Origin with a valid token.
"""

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse

LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
# JSON only: nothing here may be framed or run as a page.
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _hostname(netloc: str) -> str:
    return (urlsplit(f"//{netloc}").hostname or "").lower()


def _foreign_source(request: Request, origins: frozenset[str]) -> bool:
    source = request.headers.get("origin") or request.headers.get("referer")
    if not source:
        return False
    parts = urlsplit(source)
    if f"{parts.scheme}://{parts.netloc}" in origins:
        return False  # an origin the caller allowed for CORS (WebView, Vite dev server)
    return parts.netloc != request.headers.get("host", "")


def install_loopback_guard(app: FastAPI, origins: Iterable[str]) -> None:
    """Add the guard as the outermost middleware (call it after every other middleware)."""
    allowed = frozenset(origins)

    @app.middleware("http")
    async def loopback_guard(request: Request, call_next: Any) -> Response:
        response: Response
        if _hostname(request.headers.get("host", "")) not in LOCAL_HOSTS:
            response = PlainTextResponse("host not allowed", status_code=403)
        elif request.method not in SAFE_METHODS and _foreign_source(request, allowed):
            response = PlainTextResponse("cross-origin request refused", status_code=403)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response
