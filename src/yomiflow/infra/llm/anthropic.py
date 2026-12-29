"""Native Anthropic Messages API adapter with explicit ``cache_control`` breakpoints.

Uses Python stdlib ``urllib`` (no extra dependency) and never reads or logs credentials.
Cache breakpoints: see ``types.cache_points``.
"""

from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    ProviderError,
    RateLimitError,
    RefusalError,
    TransientError,
    TruncatedError,
    http_error,
    quoted,
    retry_after,
)
from yomiflow.infra.llm.keys import resolve_key
from yomiflow.infra.llm.profiles import ModelPrice, ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Thinking, Usage, cache_points
from yomiflow.infra.llm.vendor_text import vendor_message

DEFAULT_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 16_000
THINKING_ROOM = 8_000
LIST_MODELS_TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 10.0  # as in openai_compat: offline is said in seconds, not after timeout_s
# A 429 that waiting does not lift: the account is over its spend limit (the SDK's
# ``*SpendLimitReachedError``, read 2026-12-29).
_NO_CREDIT_CODES = frozenset({"enforced_spend_limit_reached", "contract_spend_limit_reached"})

# What each model accepts (platform.claude.com, "Thinking configuration", read 2026-12-24).
# Anything not named here is taken for a newer model: it always thinks and takes an effort.
_DATED = r"(?:-\d{8})?$"
_NO_EFFORT = re.compile(r"claude-(?:3|(?:opus|sonnet|haiku)-4(?:-[0-5])?" + _DATED + ")")
_TAKES_TEMPERATURE = re.compile(r"claude-(?:3|(?:opus|sonnet|haiku)-4(?:-[0-6])?" + _DATED + ")")
_CAN_STOP_THINKING = re.compile(
    r"claude-(?:(?:opus|sonnet)-4-[6-8]|(?:opus|sonnet)-5|haiku-5-5)" + _DATED
)
_ONLY_BETWEEN_TOOLS = re.compile(r"claude-sonnet-5-5" + _DATED)


def thinking_fields(model: str, level: Thinking) -> dict[str, Any]:
    """The request fields for a thinking level; a value the model refuses is an HTTP 400."""
    if _NO_EFFORT.match(model):
        return {}  # these think only against a token budget, which YomiFlow never sets
    if level != "off":
        return {"thinking": {"type": "adaptive"}, "output_config": {"effort": level}}
    if _CAN_STOP_THINKING.match(model):
        return {"thinking": {"type": "disabled"}}
    if _ONLY_BETWEEN_TOOLS.match(model):
        return {"thinking": {"type": "between_tools"}}
    return {"output_config": {"effort": "low"}}


def _body(exc: urllib.error.HTTPError) -> bytes:
    try:
        return exc.read(64_000)
    except http.client.HTTPException, OSError, ValueError:
        return b""  # the body broke off: the status alone still says enough


def _error_code(body: bytes) -> str:
    """``error.details.error_code``, the stable name of the cause; "" when there is none."""
    try:
        return str(json.loads(body)["error"]["details"]["error_code"])
    except ValueError, LookupError, TypeError:
        return ""


def _cache_control(long_ttl: bool) -> dict[str, str]:
    if long_ttl:
        return {"type": "ephemeral", "ttl": "1h"}
    return {"type": "ephemeral"}


def build_payload(request: LLMRequest, *, long_ttl: bool = False) -> dict[str, Any]:
    """Build the Anthropic Messages JSON payload with its cache breakpoints (`cache_points`)."""
    system_text = "\n\n".join(m.content for m in request.messages if m.role == "system")
    points = cache_points(request.messages)
    messages: list[dict[str, Any]] = []
    for idx, m in enumerate(request.messages):
        if m.role == "system":
            continue
        content: Any = m.content
        if idx in points:
            content = [{"type": "text", "text": content, "cache_control": _cache_control(long_ttl)}]
        messages.append({"role": m.role, "content": content})
    thinking = thinking_fields(request.model, request.thinking)
    kind = thinking.get("thinking", {}).get("type")
    thinks = bool(thinking) and kind not in {"disabled", "between_tools"}
    payload: dict[str, Any] = {
        "model": request.model,
        # Thinking counts toward this limit: without room for it the answer is cut off.
        "max_tokens": (request.max_output_tokens or DEFAULT_MAX_TOKENS)
        + (THINKING_ROOM if thinks else 0),
        "messages": messages,
        **thinking,
    }
    if system_text:
        payload["system"] = [
            {
                "type": "text",
                "text": system_text,
                "cache_control": _cache_control(long_ttl),
            }
        ]
    if request.temperature is not None and _TAKES_TEMPERATURE.match(request.model) and not thinks:
        payload["temperature"] = request.temperature
    return payload


def _parse_response(
    provider_name: str, request: LLMRequest, data: dict[str, Any], latency: int
) -> LLMResult:
    stop_reason = str(data.get("stop_reason") or "")
    blocks = data.get("content") or []
    text = "".join(
        str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text"
    )
    u = data.get("usage") or {}
    hit = int(u.get("cache_read_input_tokens") or 0)
    write = int(u.get("cache_creation_input_tokens") or 0)
    miss = int(u.get("input_tokens") or 0)
    usage = Usage(
        input_tokens=miss + hit + write,
        cache_hit_tokens=hit,
        cache_miss_tokens=miss,
        cache_write_tokens=write,
        output_tokens=int(u.get("output_tokens") or 0),
        reasoning_tokens=int((u.get("output_tokens_details") or {}).get("thinking_tokens") or 0),
    )
    if stop_reason == "refusal":
        raise RefusalError(f"{provider_name}: bộ lọc nội dung đã chặn câu trả lời", usage)
    if stop_reason == "max_tokens":
        raise TruncatedError(
            f"câu trả lời của {provider_name} chạm giới hạn max_tokens", usage, text
        )
    return LLMResult(
        provider=provider_name,
        model=str(data.get("model") or request.model),
        text=text,
        usage=usage,
        finish_reason=stop_reason or None,
        latency_ms=latency,
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so ``x-api-key`` is never forwarded cross-origin or downgraded."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


class _HTTPConnection(http.client.HTTPConnection):
    """Caps opening the connection; the reply then gets the whole timeout."""

    def connect(self) -> None:
        whole = self.timeout
        self.timeout = min(whole or CONNECT_TIMEOUT_S, CONNECT_TIMEOUT_S)
        try:
            super().connect()
        finally:
            self.timeout = whole
        self.sock.settimeout(whole)


class _HTTPSConnection(_HTTPConnection, http.client.HTTPSConnection):
    """The same with TLS: its handshake belongs to opening the connection."""


class _HTTPHandler(urllib.request.HTTPHandler):
    def do_open(
        self, http_class: Any, req: urllib.request.Request, **http_conn_args: Any
    ) -> http.client.HTTPResponse:
        return super().do_open(_HTTPConnection, req, **http_conn_args)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def do_open(
        self, http_class: Any, req: urllib.request.Request, **http_conn_args: Any
    ) -> http.client.HTTPResponse:
        return super().do_open(_HTTPSConnection, req, **http_conn_args)


_OPENER = urllib.request.build_opener(_NoRedirectHandler, _HTTPHandler, _HTTPSHandler)


class AnthropicNativeProvider:
    """Native Anthropic Messages adapter with explicit prompt caching breakpoints."""

    def __init__(self, profile: ProviderProfile, *, api_key: str | None = None) -> None:
        self.profile = profile
        self.name = profile.name
        profile.check_transport()
        if api_key is None:
            api_key = resolve_key(profile.api_key_env, profile.api_key_cmd, who=profile.name)
        self._api_key = api_key
        base = (profile.base_url or "https://api.anthropic.com/v1").rstrip("/")
        self._url = f"{base}/messages" if not base.endswith("/messages") else base

    @property
    def prices(self) -> dict[str, ModelPrice]:
        return self.profile.prices

    def _post(
        self, payload: dict[str, Any], headers: dict[str, str], timeout_s: float
    ) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        return self._send(
            urllib.request.Request(self._url, data=body, headers=headers, method="POST"), timeout_s
        )

    def _send(self, req: urllib.request.Request, timeout_s: float) -> dict[str, Any]:
        with _OPENER.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ProviderError(f"{self.name}: phản hồi JSON không hợp lệ")
        return parsed

    def complete(self, request: LLMRequest) -> LLMResult:
        payload = build_payload(request, long_ttl=self.profile.long_cache_ttl)
        timeout_s = float(self.profile.request_timeout())
        started = time.monotonic()
        with self._mapped_errors():
            data = self._post(payload, self._headers(), timeout_s)
        latency = int((time.monotonic() - started) * 1000)
        return _parse_response(self.name, request, data, latency)

    def list_models(self) -> list[str]:
        """Model ids of the account (``GET /v1/models``), for the model picker."""
        url = self._url.removesuffix("/messages") + "/models?limit=1000"
        with self._mapped_errors():
            data = self._send(
                urllib.request.Request(url, headers=self._headers()), LIST_MODELS_TIMEOUT_S
            )
        items = data.get("data")
        if not isinstance(items, list):
            raise ProviderError(f"{self.name}: phản hồi không phải danh sách model")
        return sorted(str(m["id"]) for m in items if isinstance(m, dict) and m.get("id"))

    def _headers(self) -> dict[str, str]:
        return {
            "content-type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            **self.profile.headers,
        }

    @contextmanager
    def _mapped_errors(self) -> Iterator[None]:
        try:
            yield
        except urllib.error.HTTPError as exc:
            body = _body(exc)
            said = vendor_message(body)
            if exc.code == 429 and _error_code(body) in _NO_CREDIT_CODES:
                raise http_error(self.name, 402, said) from None
            if exc.code == 429:
                raise RateLimitError(
                    f"{self.name}: đang bị giới hạn tốc độ (HTTP 429){quoted(said)}",
                    retry_after(exc.headers.get("retry-after")),
                ) from None
            if exc.code >= 500:
                raise TransientError(
                    f"{self.name}: máy chủ bận (HTTP {exc.code}){quoted(said)}"
                ) from None
            raise http_error(self.name, exc.code, said) from None
        except urllib.error.URLError:
            raise ConnectionLostError(
                f"không kết nối được tới {self.name}: mất mạng, bị chặn hoặc máy chủ không phản hồi"
            ) from None
        except TimeoutError:
            raise TransientError(f"{self.name}: trả lời quá chậm") from None
        except http.client.HTTPException, OSError:
            # urllib wraps only what breaks while sending; a reset or TLS error while the reply
            # is on its way comes out as a plain OSError.
            raise TransientError(f"{self.name}: kết nối bị ngắt giữa chừng") from None
        except json.JSONDecodeError, UnicodeDecodeError:
            raise ProviderError(f"{self.name}: phản hồi JSON không hợp lệ") from None
