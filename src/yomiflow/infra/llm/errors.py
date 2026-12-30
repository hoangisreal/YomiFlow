"""Typed LLM errors; callers branch on type, never on message text."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from yomiflow.shared.errors import coded

if TYPE_CHECKING:
    from yomiflow.infra.llm.types import Usage


@dataclass(frozen=True)
class FailedCall:
    """Which model call failed: what the user needs to pick another model or fix a key."""

    provider: str
    model: str
    purpose: str
    attempts: int


class LLMError(Exception):
    """Base class for every provider failure."""

    call: FailedCall | None = None  # set by LLMRunner when it gives the call up
    usage: Usage | None = None  # what the vendor reported for the failed reply: it may be billed


class MissingAPIKeyError(LLMError):
    """Env var for the provider key is unset or empty."""


class NotEnabledError(MissingAPIKeyError):
    """A connection the user has not turned on. Like one without a key: a step on it cannot
    start, and a spare model on it is left out."""


class RateLimitError(LLMError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def retry_after(header: str | None) -> float | None:
    """Seconds a ``Retry-After`` header asks for; None when it has none that can be waited (the
    form with a date is not one LLM vendors send)."""
    try:
        seconds = float(header or "")
    except ValueError:
        return None
    return seconds if 0 <= seconds < math.inf else None


class TransientError(LLMError):
    """Timeout, connection reset, 5xx: safe to retry with backoff."""


class ConnectionLostError(TransientError):
    """The request never reached the server (no network, DNS failure, connection refused or
    reset). A slow reply is a plain TransientError: the network was there."""


class NoModelCallError(TransientError):
    """A subscription agent ended its turn with a message of its own (``notice``) and never
    asked the model. Worth one more try, not the long waits meant for a busy server."""

    def __init__(self, message: str, notice: str = "") -> None:
        super().__init__(message)
        self.notice = notice


class LocalServerDownError(LLMError):
    """A local model server (Ollama, LM Studio) is not listening: say so before any call
    instead of retrying against a closed port."""


class RefusalError(LLMError):
    """Model or safety filter declined; caller may fall back to another family.

    Carries the usage when the vendor sent one: a refusal is billed like any other reply.
    """

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class ProviderError(LLMError):
    """Non-retryable: auth, bad request, unknown model."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class FatalProviderError(ProviderError):
    """401/402/403/404: every later call fails the same way; stop the whole run."""


class NetworkDownError(FatalProviderError):
    """Several scenes in a row could not reach the model even after retries: the network (or
    the model's server) is gone. The run pauses with what it has; a resume picks up the failed
    scenes once the connection is back."""


class SandboxViolationError(FatalProviderError):
    """The agent used a tool outside its job folder: the session was cancelled, the run stops."""


class AccountError(FatalProviderError):
    """The account cannot serve this run (key rejected, no credit, plan quota used up, signed
    out). Only a model route the user listed may switch to its next model on this; a lone
    refusal fallback never does (ADR-0008)."""


class RequestRejectedError(ProviderError):
    """400/422: this request was refused (bad parameters, or DeepSeek's input content filter,
    which answers 400 "Content Exists Risk"); other scenes may still go through."""


# What each status means for the user, and the code the app says it by.
_HTTP_CODES = {
    400: "llm_http_400",
    401: "llm_http_401",
    402: "llm_http_402",
    403: "llm_http_403",
    404: "llm_http_404",
    422: "llm_http_422",
    0: "llm_http",  # any other status
}
_HINTS = {
    400: "yêu cầu không hợp lệ (tham số sai, quá dài, hoặc bị bộ lọc nội dung chặn)",
    401: "key sai hoặc đã bị thu hồi",
    402: "hết tiền trong tài khoản nhà cung cấp",
    403: "key không có quyền dùng model/endpoint này",
    404: "model hoặc endpoint không tồn tại (kiểm tra tên model)",
    422: "tham số không hợp lệ",
}


def http_error(provider: str, status: int, said: str = "") -> ProviderError:
    """Typed error for a non-retryable HTTP status, with a human hint and what the vendor
    ``said`` (only through ``vendor_message``, which masks keys)."""
    if status == 401:
        said = ""  # it says no more than the hint, and it is where vendors quote the key
    hint = _HINTS.get(status, "lỗi không thử lại được")
    message = f"{provider} HTTP {status}: {hint}{quoted(said)}"
    err: ProviderError
    if status in {401, 402, 403}:
        err = AccountError(message, status)
    elif status == 404:
        err = FatalProviderError(message, status)
    elif status in {400, 422}:
        err = RequestRejectedError(message, status)
    else:
        err = ProviderError(message, status)
    code = _HTTP_CODES.get(status, _HTTP_CODES[0])
    return coded(err, code, name=provider, status=status, said=said)


def quoted(said: str) -> str:
    """The end of an error message that quotes the vendor; "" when it said nothing."""
    return f" (nhà cung cấp trả lời: “{said}”)" if said else ""


def call_of(err: BaseException) -> FailedCall | None:
    """The model call ``err``, or the error it was raised from, comes from."""
    seen: set[int] = set()
    cur: BaseException | None = err
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, LLMError) and cur.call is not None:
            return cur.call
        cur = cur.__cause__
    return None


class UnansweredError(LLMError):
    """The program ended while the model was still answering: the vendor bills an answer nobody
    received."""


class TruncatedError(LLMError):
    """Output hit the token limit; the reply is incomplete.

    Carries the usage: the vendor bills the tokens even though the reply is useless, and the
    budget must count them.
    """

    def __init__(self, message: str, usage: Usage | None = None, partial_text: str = "") -> None:
        super().__init__(message)
        self.usage = usage
        self.partial_text = partial_text  # for diagnosis (e.g. a repetition loop); never parsed


class BudgetExceededError(LLMError):
    """The next call would push spending over the configured budget."""


def llm_error_code(err: LLMError) -> str:
    """A stable code for a model error that carries none, by its kind: the app says it in its
    own language instead of showing a class name and the vendor's English."""
    kinds: tuple[tuple[type[LLMError], str], ...] = (
        (MissingAPIKeyError, "llm_missing_key"),
        (RateLimitError, "llm_rate_limited"),
        # Before TransientError, its base: "check your network" is a different fix from "wait".
        (ConnectionLostError, "llm_offline"),
        (TransientError, "llm_unavailable"),
        (RefusalError, "llm_refused"),
        (TruncatedError, "llm_truncated"),
        (UnansweredError, "llm_unanswered"),
        (AccountError, "llm_account"),
        (ProviderError, "llm_provider"),
    )
    return next((code for kind, code in kinds if isinstance(err, kind)), "llm_failed")
