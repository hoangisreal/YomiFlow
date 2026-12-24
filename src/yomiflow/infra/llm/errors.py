"""Typed LLM errors; callers branch on type, never on message text."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yomiflow.infra.llm.types import Usage


class LLMError(Exception):
    """Base class for every provider failure."""


class MissingAPIKeyError(LLMError):
    """Env var for the provider key is unset or empty."""


class RateLimitError(LLMError):
    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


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


class CallsStoppedError(LLMError):
    """The run was stopped (Ctrl-C) while this call still waited for its turn: nothing sent."""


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


class AccountError(FatalProviderError):
    """The account cannot serve this run (key rejected, no credit, plan quota used up, signed
    out). Only a model route the user listed may switch to its next model on this; a lone
    refusal fallback never does (ADR-0008)."""


class RequestRejectedError(ProviderError):
    """400/422: this request was refused (bad parameters, or DeepSeek's input content filter,
    which answers 400 "Content Exists Risk"); other scenes may still go through."""


# What each status means for the user; vendor bodies are never shown (they can echo the key).
_HINTS = {
    400: "yêu cầu không hợp lệ (tham số sai, quá dài, hoặc bị bộ lọc nội dung chặn)",
    401: "key sai hoặc đã bị thu hồi",
    402: "hết tiền trong tài khoản nhà cung cấp",
    403: "key không có quyền dùng model/endpoint này",
    404: "model hoặc endpoint không tồn tại (kiểm tra tên model)",
    422: "tham số không hợp lệ",
}


def http_error(provider: str, status: int) -> ProviderError:
    """Typed error for a non-retryable HTTP status, with a human hint and no vendor body."""
    hint = _HINTS.get(status, "lỗi không thử lại được")
    message = f"{provider} HTTP {status}: {hint}"
    if status in {401, 402, 403}:
        return AccountError(message, status)
    if status == 404:
        return FatalProviderError(message, status)
    if status in {400, 422}:
        return RequestRejectedError(message, status)
    return ProviderError(message, status)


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
        (AccountError, "llm_account"),
        (ProviderError, "llm_provider"),
    )
    return next((code for kind, code in kinds if isinstance(err, kind)), "llm_failed")
