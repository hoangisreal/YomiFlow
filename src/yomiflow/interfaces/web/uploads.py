"""Size limits on request bodies, and uploads copied to a temp file."""

import os
import re
import tempfile
from pathlib import Path

from fastapi import UploadFile
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from yomiflow.content.epub.style import MAX_FONT_BYTES
from yomiflow.engines.align.reader import MAX_REFERENCE_BYTES
from yomiflow.interfaces.web.errors import http_error

MAX_UPLOAD = 512 << 20  # bytes; real light-novel EPUBs are far smaller


def save_upload(
    data_dir: Path, file: UploadFile, *, limit: int = MAX_UPLOAD, code: str = "file_too_large"
) -> Path:
    """Copy an upload to a temp file in the data dir, stopping at ``limit`` (413)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=data_dir, suffix=".upload")
    path = Path(name)
    copied = 0
    try:
        with os.fdopen(fd, "wb") as tmp:
            while chunk := file.file.read(1 << 20):
                copied += len(chunk)
                if copied > limit:  # a lying Content-Length must not fill the disk
                    break
                tmp.write(chunk)
    except BaseException:
        # Closed first (Windows cannot delete an open file); a full disk keeps no partial copy.
        path.unlink(missing_ok=True)
        raise
    if copied > limit:
        path.unlink(missing_ok=True)
        detail = f"tệp quá lớn (giới hạn {limit >> 20} MB)"
        raise http_error(413, None, detail, code, mb=limit >> 20)
    return path


UPLOAD_PATHS = frozenset({"/api/v1/volumes/import", "/api/v1/imports", "/api/v1/fonts"})
# Uploads under a volume id: a reference translation (ADR-0017).
_UPLOAD_PATTERN = re.compile(r"/api/v1/volumes/\d+/reference")
MAX_JSON_BODY = 8 << 20  # bytes


def _is_upload(path: str) -> bool:
    return path in UPLOAD_PATHS or _UPLOAD_PATTERN.fullmatch(path) is not None


async def _buffered(receive: Receive, limit: int) -> tuple[int, Receive, bool]:
    """Read a whole request body of unknown length, up to ``limit`` bytes. Returns how much
    was read, a receive that replays it, and whether it went past the limit."""
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break  # the client went away: let the app see it
        chunks.append(message.get("body", b""))
        size += len(chunks[-1])
        if size > limit:
            return size, receive, True
        if not message.get("more_body", False):
            break
    replayed = False

    async def replay() -> Message:
        nonlocal replayed
        if replayed:
            return await receive()
        replayed = True
        return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

    return size, replay, False


class UploadLimit:
    """Refuse an upload by its Content-Length before the body is read.

    Starlette spools a multipart file part to a temp file in full before the route runs, so a
    check in the route comes after the disk filled. No length (chunked) is refused too: the
    WebView's ``fetch(FormData)`` always sends one. Plain ASGI so it covers both apps.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in {"POST", "PUT", "PATCH"}
            and not (scope["method"] == "POST" and _is_upload(scope["path"]))
        ):
            # JSON bodies (a whole notebook is a few hundred KB): refuse a huge one by its
            # length instead of parsing it in memory.
            length = Headers(scope=scope).get("content-length", "")
            too_large = length.isdigit() and int(length) > MAX_JSON_BODY
            if not length.isdigit():
                # No length (chunked): read it here, counting, and hand the app what was read.
                _, receive, too_large = await _buffered(receive, MAX_JSON_BODY)
            if too_large:
                mb = MAX_JSON_BODY >> 20
                body = {
                    "detail": f"dữ liệu gửi lên quá lớn (giới hạn {mb} MB)",
                    "code": "body_too_large",
                    "params": {"mb": mb},
                }
                await JSONResponse(body, status_code=413)(scope, receive, send)
                return
        if scope["type"] == "http" and scope["method"] == "POST" and _is_upload(scope["path"]):
            is_ref = _UPLOAD_PATTERN.fullmatch(scope["path"]) is not None
            is_font = scope["path"] == "/api/v1/fonts"
            cap = MAX_REFERENCE_BYTES if is_ref else MAX_FONT_BYTES if is_font else MAX_UPLOAD
            err_code = (
                "reference_too_large"
                if is_ref
                else "font_too_large"
                if is_font
                else "file_too_large"
            )
            length = Headers(scope=scope).get("content-length", "")
            if not length.isdigit() or int(length) > cap + (64 << 10):  # + form fields
                mb = cap >> 20
                body = {
                    "detail": f"tệp quá lớn (giới hạn {mb} MB)",
                    "code": err_code,
                    "params": {"mb": mb},
                }
                deny = JSONResponse(body, status_code=413)
                await deny(scope, receive, send)
                return
        await self.app(scope, receive, send)
