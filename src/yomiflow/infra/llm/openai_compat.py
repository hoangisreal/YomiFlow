"""One adapter for every OpenAI-compatible chat-completions API.

A :class:`~yomiflow.infra.llm.profiles.ProviderProfile` supplies the base URL, key source, thinking
switch and price table. Vendor differences handled here (checked 2026-12-06):

* DeepSeek: thinking is on by default for ``deepseek-flash``/``deepseek-v4-pro`` and switched
  with ``extra_body={"thinking": {"type": ...}}``; cache usage is ``prompt_cache_hit_tokens`` /
  ``prompt_cache_miss_tokens``.
* OpenAI, Groq, xAI, Mistral, OpenRouter: cached tokens in ``prompt_tokens_details.cached_tokens``;
  Together sometimes reports a top-level ``usage.cached_tokens``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar

import openai
from openai import OpenAI

from yomiflow import __version__
from yomiflow.infra.llm.effort import openai_effort, openrouter_effort
from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    ProviderError,
    RateLimitError,
    RefusalError,
    TransientError,
    TruncatedError,
    http_error,
    quoted,
)
from yomiflow.infra.llm.keys import resolve_key
from yomiflow.infra.llm.profiles import (
    DEEPSEEK_EFFORTS,
    ModelPrice,
    ModelReasoning,
    ProviderProfile,
    nearest_effort,
)
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage, cache_points
from yomiflow.infra.llm.vendor_text import vendor_message
from yomiflow.shared.errors import coded

if TYPE_CHECKING:
    import httpx2  # the openai SDK's transport (not httpx); only tests pass a client in

logger = logging.getLogger(__name__)

# Sent to local servers that ignore keys, so no real secret leaves for them.
LOCAL_DUMMY_KEY = "local-no-key"
LIST_MODELS_TIMEOUT_S = 15.0
# Opening the connection, apart from the long wait for the answer: a dropped network then fails
# in seconds, not after timeout_s (600 s for a cloud API). The SDK's own default is 5 s; 10 s
# leaves room for a slow but working link (trial report 2026-12-18).
CONNECT_TIMEOUT_S = 10.0


def _retry_after(exc: openai.APIStatusError) -> float | None:
    value = exc.response.headers.get("retry-after") if exc.response is not None else None
    try:
        return float(value) if value is not None else None
    except ValueError:
        return None


def _int(obj: Any, name: str) -> int:
    """A token count; 0 when the vendor left it out or sent something that is not a number."""
    return int(_non_negative_float(getattr(obj, name, None)) or 0)


def _text(content: Any) -> str:
    """The answer without its reasoning: Mistral's reasoning models send a list of typed chunks
    where the others send a string."""
    if isinstance(content, list):
        parts = [_extra_field(c, "text") for c in content if _extra_field(c, "type") == "text"]
        return "".join(p for p in parts if isinstance(p, str))
    return content if isinstance(content, str) else ""


def _non_negative_float(value: Any) -> float | None:
    """Parse a finite float >= 0; reject bool, None, garbage strings and sentinels like '-1'."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except TypeError, ValueError, OverflowError:
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _extra_field(obj: Any, name: str) -> Any:
    if isinstance(obj, dict):
        return obj.get(name)
    value = getattr(obj, name, None)
    if value is not None:
        return value
    extra = getattr(obj, "model_extra", None)
    return extra.get(name) if isinstance(extra, dict) else None


def _usage_cost(u: Any) -> float | None:
    """Exact USD reported by the provider in ``usage.cost`` (e.g. OpenRouter), if valid."""
    if u is None:
        return None
    return _non_negative_float(_extra_field(u, "cost"))


def _model_price_from_item(item: Any) -> ModelPrice | None:
    """Convert OpenRouter-style ``pricing`` (USD per token) to :class:`ModelPrice` (USD / 1M)."""
    pricing = _extra_field(item, "pricing")
    if pricing is None:
        return None
    prompt = _non_negative_float(_extra_field(pricing, "prompt"))
    completion = _non_negative_float(_extra_field(pricing, "completion"))
    if prompt is None or completion is None:
        return None
    cached = _non_negative_float(_extra_field(pricing, "input_cache_read"))
    write = _non_negative_float(_extra_field(pricing, "input_cache_write"))
    return ModelPrice(
        input=round(prompt * 1_000_000, 10),
        output=round(completion * 1_000_000, 10),
        cached_input=round(cached * 1_000_000, 10) if cached is not None else None,
        cache_write=round(write * 1_000_000, 10) if write is not None else None,
    )


def _model_reasoning_from_item(item: Any) -> ModelReasoning | None:
    """Read a model's ``reasoning`` metadata (OpenRouter) when the gateway advertises it."""
    raw = _extra_field(item, "reasoning")
    if not isinstance(raw, dict) and not hasattr(raw, "__dict__"):
        return None
    mandatory = _extra_field(raw, "mandatory")
    if not isinstance(mandatory, bool):
        return None  # incomplete metadata must fall back to the safe effort, not "disabled"
    efforts = _extra_field(raw, "supported_efforts")
    supported = (
        tuple(e for e in efforts if isinstance(e, str))
        if isinstance(efforts, (list, tuple))
        else ()
    )
    return ModelReasoning(mandatory=mandatory, supported_efforts=supported)


def _cache_tokens(u: Any) -> tuple[int, int, int]:
    """(hit, miss, write) from whichever usage shape the vendor returned; miss 0 means "unknown"."""
    if u is None:
        return 0, 0, 0
    details = getattr(u, "prompt_tokens_details", None)
    write = _int(details, "cache_write_tokens") or _int(u, "cache_creation_input_tokens")
    hit, miss = _int(u, "prompt_cache_hit_tokens"), _int(u, "prompt_cache_miss_tokens")
    if hit or miss:
        return hit, miss, write
    hit = _int(details, "cached_tokens") or _int(u, "cached_tokens")
    prompt = _int(u, "prompt_tokens")
    return hit, max(prompt - hit - write, 0), write


def _usage(u: Any) -> Usage:
    hit, miss, write = _cache_tokens(u)
    return Usage(
        input_tokens=_int(u, "prompt_tokens"),
        cache_hit_tokens=hit,
        cache_miss_tokens=miss,
        cache_write_tokens=write,
        output_tokens=_int(u, "completion_tokens"),
        reasoning_tokens=_int(getattr(u, "completion_tokens_details", None), "reasoning_tokens"),
        cost_usd=_usage_cost(u),
    )


def user_agent() -> str:
    # Gateways (OpenCode Go) ask clients to name themselves instead of "OpenAI/Python".
    return f"YomiFlow/{__version__}"


def make_client(
    profile: ProviderProfile, key: str, *, http_client: httpx2.Client | None = None
) -> OpenAI:
    return OpenAI(
        api_key=key,
        base_url=profile.base_url,
        max_retries=0,  # retries are owned by our backoff layer
        # The profile's timeout_s (a local model on a CPU can take many minutes per scene).
        timeout=openai.Timeout(profile.request_timeout(), connect=CONNECT_TIMEOUT_S),
        default_headers={"User-Agent": user_agent(), **profile.headers},
        http_client=http_client,
    )


def session_id(messages: Sequence[Message]) -> str:
    """Stable id for one conversation: a hash of its first two messages (system + chapter).

    Every scene, fix and review of one chapter part starts with the same two messages, so they
    share an id and a gateway keeps them on the server that holds their prompt cache. A hash,
    so no book text travels in a header.
    """
    digest = hashlib.sha256()
    for m in messages[:2]:
        digest.update(f"{m.role}\0{m.content}\0".encode())
    return digest.hexdigest()[:32]


# OpenAI (and gateways copying it) report an empty balance as HTTP 429 with one of these in the
# error's ``code``/``type`` instead of 402; backing off cannot refill the account.
_NO_CREDIT_CODES = frozenset({"insufficient_quota", "billing_hard_limit_reached"})
# Request timeout and conflict: the SDK's own retries, which are off here, repeat them too.
_PASSING_4XX = frozenset({408, 409})


def _unreachable(who: str) -> str:
    return f"không kết nối được tới {who}: mất mạng, bị chặn hoặc máy chủ không phản hồi"


def _cause_is(exc: BaseException, *names: str) -> bool:
    """The SDK error was raised from one of the transport's (httpx) errors of these names.
    Matched by name: the SDK's transport package is an implementation detail."""
    cause = exc.__cause__
    return cause is not None and any(c.__name__ in names for c in type(cause).__mro__)


def _never_connected(exc: BaseException) -> bool:
    """No connection was opened (DNS, refused, unreachable, connect timeout, a proxy that
    refused the tunnel): the network or
    the server is not there. A connection that opened and then broke (ReadError, a dropped
    reply) reached the server, which is busy or flaky: that keeps the full retries."""
    if exc.__cause__ is None:
        return True  # nothing says the server answered: treat it as unreachable, as before
    # ProxyError: the proxy could not, or would not, open the tunnel (offline behind a proxy,
    # or a blocked host): the server was not reached either.
    return _cause_is(exc, "ConnectError", "ConnectTimeout", "ProxyError")


@contextmanager
def _mapped_errors(who: str) -> Iterator[None]:
    try:
        yield
    except openai.RateLimitError as exc:
        if {exc.code, exc.type} & _NO_CREDIT_CODES:
            # Same as a 402 (AccountError: a model route moves on, the CLI says "hết tiền"); no
            # chained cause, like every other status error below.
            raise http_error(who, 402, vendor_message(exc.body)) from None
        said = quoted(vendor_message(exc.body))
        raise RateLimitError(
            f"{who}: đang bị giới hạn tốc độ (HTTP 429){said}", _retry_after(exc)
        ) from exc
    except openai.InternalServerError as exc:
        said = quoted(vendor_message(exc.body))
        raise TransientError(
            f"{who}: máy chủ bận hoặc lỗi tạm thời (HTTP {exc.status_code}){said}"
        ) from exc
    except openai.APITimeoutError as exc:
        # APITimeoutError subclasses APIConnectionError: a slow server is not a lost network...
        if _cause_is(exc, "ConnectTimeout"):
            # ...but a connection that never opened is.
            raise ConnectionLostError(_unreachable(who)) from exc
        raise TransientError(f"{who}: máy chủ trả lời chậm, quá thời gian chờ") from exc
    except openai.APIConnectionError as exc:
        if _never_connected(exc):
            raise ConnectionLostError(_unreachable(who)) from exc
        raise TransientError(f"{who}: kết nối bị ngắt giữa chừng") from exc
    except openai.APIStatusError as exc:
        # The vendor's message only through vendor_message, and no chained cause: error bodies
        # can echo part of the key ("****abcd") and a traceback of the cause would log it.
        said = vendor_message(exc.body)
        if exc.status_code in _PASSING_4XX:
            raise TransientError(
                f"{who}: máy chủ bận hoặc lỗi tạm thời (HTTP {exc.status_code}){quoted(said)}"
            ) from None
        raise http_error(who, exc.status_code, said) from None


class OpenAICompatProvider:
    # One gate per provider name for the whole process: every job and runner shares it, so a
    # local server gets one request at a time however many chapters run (max_parallel).
    _gates: ClassVar[dict[str, threading.BoundedSemaphore]] = {}
    _gates_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        client: Any | None = None,
        model_reasoning: Mapping[str, ModelReasoning] | None = None,
    ) -> None:
        self.profile = profile
        self.name = profile.name
        self.last_model_prices: dict[str, ModelPrice] = {}
        self.last_model_reasoning: dict[str, ModelReasoning] = {}
        # Reasoning metadata from an earlier GET /models cache (model id -> capabilities).
        self.model_reasoning = dict(model_reasoning or {})
        limit = profile.parallel_limit()
        self._gate: threading.BoundedSemaphore | None = None
        if limit is not None:
            with OpenAICompatProvider._gates_lock:
                self._gate = OpenAICompatProvider._gates.setdefault(
                    f"{profile.name}:{limit}", threading.BoundedSemaphore(limit)
                )
        if client is None:
            profile.check_transport()
            if profile.requires_key:
                key = resolve_key(profile.api_key_env, profile.api_key_cmd, who=profile.name)
            else:
                key = LOCAL_DUMMY_KEY
            client = make_client(profile, key)
        self._client = client

    def list_models_with_prices(self) -> tuple[list[str], dict[str, ModelPrice]]:
        """Model ids and any per-model pricing returned by ``GET /models`` (e.g. OpenRouter).

        A short timeout: the user is waiting on a button, not a chapter. Anything that is not a
        model list (a mistyped base_url answering 200 with an HTML page) is a ProviderError.
        """
        with _mapped_errors(self.name):
            try:
                page = self._client.with_options(timeout=LIST_MODELS_TIMEOUT_S).models.list()
                items = list(page)
                ids = {m.id for m in items}
            except openai.APIStatusError, openai.APIConnectionError:
                raise  # mapped above: rate limit, auth, timeout...
            except (openai.APIError, AttributeError, TypeError, ValueError) as exc:
                raise _not_a_model_list(self.name, type(exc).__name__) from None
        if not all(isinstance(i, str) for i in ids):
            raise _not_a_model_list(self.name)
        prices: dict[str, ModelPrice] = {}
        reasoning: dict[str, ModelReasoning] = {}
        for item in items:
            if (mp := _model_price_from_item(item)) is not None:
                prices[item.id] = mp
            if (mr := _model_reasoning_from_item(item)) is not None:
                reasoning[item.id] = mr
        self.last_model_prices = prices
        self.last_model_reasoning = reasoning
        return sorted(ids), prices

    def list_models(self) -> list[str]:
        """Model ids the endpoint offers (``GET /models``), for the model picker."""
        ids, _prices = self.list_models_with_prices()
        return ids

    @property
    def prices(self) -> dict[str, ModelPrice]:
        return self.profile.prices

    def _thinking_kwargs(self, request: LLMRequest) -> dict[str, Any]:
        style = self.profile.thinking
        if style == "deepseek":
            out: dict[str, Any] = {
                "extra_body": {
                    "thinking": {"type": "disabled" if request.thinking == "off" else "enabled"}
                }
            }
            if request.thinking != "off":
                out["reasoning_effort"] = nearest_effort(request.thinking, DEEPSEEK_EFFORTS)
            return out
        if style == "effort":
            effort = openai_effort(request.model, request.thinking)
            return {"reasoning_effort": effort} if effort else {}
        if style == "openrouter":
            info = self.model_reasoning.get(request.model)
            effort = openrouter_effort(info, request.thinking)
            reasoning: dict[str, str | bool] = {"effort": effort} if effort else {"enabled": False}
            return {"extra_body": {"reasoning": reasoning}}
        return {}

    def complete(self, request: LLMRequest) -> LLMResult:
        kwargs = self._thinking_kwargs(request)
        if request.max_output_tokens is not None:
            # OpenAI's reasoning models (o-series, gpt-5) refuse ``max_tokens`` with a 400; the
            # newer name is accepted by all its chat models, so the "effort" style (OpenAI's own
            # reasoning API) uses it. Other vendors keep ``max_tokens``, which they all know.
            limit = "max_completion_tokens" if self.profile.thinking == "effort" else "max_tokens"
            kwargs[limit] = request.max_output_tokens
        if request.temperature is not None:
            kwargs["temperature"] = request.temperature
        if request.json_mode and self.profile.caps_for(request.model).json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.profile.session_header:
            kwargs["extra_headers"] = {self.profile.session_header: session_id(request.messages)}
        if self.profile.cache_key_param:
            kwargs["prompt_cache_key"] = session_id(request.messages)
        messages: list[Any] = [{"role": m.role, "content": m.content} for m in request.messages]
        if self.profile.cache_marks and request.model.startswith(self.profile.cache_marks):
            for i in cache_points(request.messages):
                part = {"type": "text", "text": messages[i]["content"]}
                messages[i]["content"] = [{**part, "cache_control": {"type": "ephemeral"}}]
        who = self.name
        started = time.monotonic()
        with self._gate or contextlib.nullcontext(), _mapped_errors(who):
            started = time.monotonic()  # time in the queue is not the model's latency
            try:
                resp = self._client.chat.completions.create(
                    model=request.model, messages=messages, **kwargs
                )
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                # The SDK lets these through. No chained cause: they hold the whole reply.
                raise _unreadable_json(who, exc) from None
        latency = int((time.monotonic() - started) * 1000)
        if isinstance(resp, str) and not resp.strip():  # an empty reply says nothing about the URL
            raise TransientError(f"{who}: câu trả lời trống")
        if not hasattr(resp, "choices"):  # the SDK hands a web page over as a plain str
            raise _not_openai(who)
        usage = _usage(getattr(resp, "usage", None))
        if not resp.choices:
            raise _failed_upstream(who, _extra_field(resp, "error"), "choices rỗng", usage)
        if not isinstance(resp.choices, list):
            raise _not_openai(who)
        choice = resp.choices[0]
        finish = getattr(choice, "finish_reason", None)
        refused = finish == "content_filter"
        error = _extra_field(choice, "error") or _extra_field(resp, "error")
        if not refused and (error or finish == "error"):
            raise _failed_upstream(who, error, "choices báo lỗi", usage)
        message = getattr(choice, "message", None)
        if not refused and not hasattr(message, "content"):
            raise _not_openai(who)
        text = _text(getattr(message, "content", None))  # never reasoning_content
        if refused:
            raise RefusalError(f"{who}: bộ lọc nội dung đã chặn câu trả lời", usage)
        if finish == "length":
            raise TruncatedError(f"câu trả lời của {who} chạm giới hạn max_tokens", usage, text)
        return LLMResult(
            provider=self.name,
            model=resp.model if resp.model and isinstance(resp.model, str) else request.model,
            text=text,
            usage=usage,
            finish_reason=finish if isinstance(finish, str) else None,
            latency_ms=latency,
        )


def _not_openai(who: str) -> ProviderError:
    """The address answered 200 with something else (a web page, a sign-in portal, another
    API). Fatal: every later call would get the same page."""
    return coded(
        FatalProviderError(
            f"{who}: địa chỉ này không trả lời như một API tương thích OpenAI; hãy kiểm tra "
            "Base URL (thường kết thúc bằng /v1)"
        ),
        "llm_not_openai",
        conn=who,
    )


def _failed_upstream(who: str, error: Any, what: str, usage: Usage) -> LLMError:
    """A gateway answered 200 and then its upstream failed (OpenRouter): the status is in the
    body, and any text beside it stops halfway. The same kinds as ``_mapped_errors``, but a
    refused key or model is not fatal here: it is the upstream's, and the gateway may pick
    another one for the next call."""
    code = _extra_field(error, "code")
    status = int(_non_negative_float(code) or 0)
    said = vendor_message({"error": error}) if error else ""
    err: LLMError
    kinds = {c for c in (code, _extra_field(error, "type")) if isinstance(c, str)}
    if kinds & _NO_CREDIT_CODES:
        err = http_error(who, 402, said)
    elif status == 429:
        err = RateLimitError(f"{who}: đang bị giới hạn tốc độ (HTTP 429){quoted(said)}")
    elif status in _PASSING_4XX or 500 <= status < 600:
        err = TransientError(f"{who}: máy chủ bận hoặc lỗi tạm thời (HTTP {status}){quoted(said)}")
    elif status in {400, 422}:
        err = http_error(who, status, said)
    else:
        err = ProviderError(f"{who} không trả về câu trả lời nào ({what}){quoted(said)}")
    err.usage = usage if usage != Usage() else None
    return err


def _unreadable_json(who: str, exc: json.JSONDecodeError | UnicodeDecodeError) -> LLMError:
    """A page labelled as JSON is a wrong address; anything else is a reply cut on its way
    (also inside a UTF-8 character), which a retry can get whole."""
    if isinstance(exc, json.JSONDecodeError) and exc.doc.lstrip().startswith("<"):
        return _not_openai(who)
    return TransientError(f"{who}: câu trả lời bị cắt giữa chừng (JSON không đọc được)")


def _not_a_model_list(who: str, kind: str = "") -> ProviderError:
    """``GET /models`` answered with something else: usually a mistyped base_url."""
    what = f"{kind}: " if kind else ""
    return coded(
        ProviderError(f"{who}: {what}không phải danh sách model; hãy kiểm tra base_url"),
        "model_list_invalid",
        conn=who,
    )
