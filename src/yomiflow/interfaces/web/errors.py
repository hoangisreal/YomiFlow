"""Typed errors of the use cases as HTTP answers with a stable code (ADR-0011)."""

import logging
import secrets
from collections.abc import Callable

from fastapi import HTTPException, Request, Response
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from yomiflow.infra.secrets.backend import BackendChoiceNeeded, VaultLocked
from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.secrets.vault import WrongPasswordError
from yomiflow.infra.store.errors import NotFoundError, StoreError, is_disk_full
from yomiflow.interfaces.web.jobs.kinds import UnknownJobError
from yomiflow.interfaces.web.jobs.manager import INTERNAL_ERROR
from yomiflow.shared.errors import Param, code_of, coded
from yomiflow.usecases import services

logger = logging.getLogger(__name__)


def http_error(
    status: int,
    err: BaseException | None,
    detail: str | None = None,
    code: str | None = None,
    **params: Param,
) -> HTTPException:
    """An HTTP error that also names what went wrong as a stable code the app translates
    (ADR-0011): the code ``coded`` put on ``err`` wins over the ``code``/``params`` given here."""
    exc = HTTPException(status, detail if detail is not None else str(err))
    found = code_of(err) if err is not None else None
    if found is not None:
        return coded(exc, found[0], **found[1])
    return coded(exc, code, **params) if code else exc


def job_running() -> HTTPException:
    return http_error(409, None, "đang có job chạy cho tập này", "job_running")


def _not_found(err: NotFoundError) -> HTTPException:
    return http_error(404, err, f"không tìm thấy: {err}", "not_found", what=str(err))


def opened(fn: Callable[[], None]) -> None:
    try:
        call(fn)
    except OSError as err:  # no xdg-open, no default browser...
        raise http_error(
            503, err, f"không mở được: {err}", "open_failed", reason=str(err)
        ) from None


def call[T](fn: Callable[[], T]) -> T:
    """Map typed service errors to HTTP statuses; messages name entries, never values."""
    try:
        return fn()
    except NotFoundError as err:
        raise _not_found(err) from None
    except services.SettingsBusyError as err:
        raise http_error(409, err) from None
    except services.SecretBusyError as err:
        raise http_error(429, err) from None
    except services.SecretActionError as err:
        raise http_error(409, err) from None
    except WrongPasswordError:
        raise http_error(403, None, "sai mật khẩu chủ", "wrong_master_password") from None
    except VaultLocked as err:
        raise http_error(423, err) from None
    except BackendChoiceNeeded as err:
        detail = f"{err}; chọn vault hoặc session"
        raise http_error(409, err, detail, "secret_backend_choice") from None
    except SecretStoreError as err:
        detail = f"kho bí mật lỗi: {err}"
        raise http_error(503, err, detail, "secret_store_failed", reason=str(err)) from None
    except ValueError as err:
        raise http_error(422, err) from None


def store_call[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    except NotFoundError as err:
        raise _not_found(err) from None
    except UnknownJobError as err:
        raise http_error(422, err) from None
    except StoreError as err:  # archived volume, lock held by another run
        raise http_error(409, err) from None


def route_call[T](fn: Callable[[], T]) -> T:
    try:
        return store_call(fn)
    except services.RouteError as err:
        raise http_error(409, err) from None
    except ValueError as err:
        raise http_error(422, err) from None


def edit_call[T](fn: Callable[[], T]) -> T:
    """Like ``store_call``, plus 422 for text the book cannot take (broken placeholders)."""
    try:
        return store_call(fn)
    except ValueError as err:
        raise http_error(422, err) from None


def _fixable(err: Exception) -> HTTPException | None:
    """What the reader can put right alone, wherever a route met it: not a crash of ours."""
    if is_disk_full(err):
        detail = "ổ đĩa đã đầy nên chưa lưu được; hãy giải phóng dung lượng rồi thử lại"
        return http_error(507, err, detail, "disk_full_now")
    if isinstance(err, PermissionError) and err.filename is not None:
        path, reason = str(err.filename2 or err.filename), str(err.strerror or err)
        detail = (
            f"không đọc hoặc ghi được {path} ({reason}); đóng file nếu app khác đang mở, hoặc xem "
            "lại quyền của nó, rồi thử lại"
        )
        return http_error(409, err, detail, "file_locked", path=path, reason=reason)
    return None


class CatchCrash:
    """An exception no route expected becomes a coded 500 whose ``ref`` finds the traceback in
    the log. Starlette's own handler sits outside CORS, so the app saw its plain 500 as "cannot
    reach the core"; this one is the innermost middleware."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def watched(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, watched)
        except Exception as exc:
            if started:  # the headers are gone: only the connection can still say it failed
                raise
            if (known := _fixable(exc)) is not None:
                logger.warning("%s %s: %s", scope["method"], scope["path"], known.detail)
                answer = await on_http_error(Request(scope), known)
                await answer(scope, receive, send)
                return
            ref = secrets.token_hex(3)
            logger.exception("lỗi %s ở %s %s", ref, scope["method"], scope["path"])
            # The class only: a validation error quotes its input, which can be the book's text.
            reason = type(exc).__name__
            detail = f"lỗi không lường trước ({reason}); tìm mã {ref} trong nhật ký"
            found = code_of(exc)
            code, params = found or (INTERNAL_ERROR, {"reason": reason, "ref": ref})
            body = {"detail": detail, "code": code, "params": params}
            await JSONResponse(body, status_code=500)(scope, receive, send)


async def on_http_error(request: Request, exc: Exception) -> Response:
    """FastAPI's body plus the error's stable ``code`` and ``params`` when it has them."""
    assert isinstance(exc, StarletteHTTPException)
    found = code_of(exc)
    if found is None:
        return await http_exception_handler(request, exc)
    code, params = found
    body = {"detail": exc.detail, "code": code, "params": params}
    return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)


async def on_validation_error(request: Request, exc: Exception) -> Response:
    """FastAPI's default 422 echoes the rejected ``input`` (a key sent as text/plain, or under
    a wrong field name); under /api/v1 only where and why is returned."""
    assert isinstance(exc, RequestValidationError)
    if not request.url.path.startswith("/api/v1/"):
        return await request_validation_exception_handler(request, exc)
    detail = [
        {"loc": e.get("loc"), "type": e.get("type"), "msg": e.get("msg")} for e in exc.errors()
    ]
    # The app says this in its own language (ADR-0011); "detail" keeps its list for old clients.
    names = [str(n) for e in exc.errors() for n in e.get("loc", ())[-1:] if isinstance(n, str)]
    fields = ", ".join(dict.fromkeys(names)) or "body"
    body = {"detail": detail, "code": "invalid_request", "params": {"fields": fields}}
    return JSONResponse(body, status_code=422)
