"""Native Anthropic Messages API adapter with explicit ``cache_control`` breakpoints.

Uses Python stdlib ``urllib`` (no extra dependency) and never reads or logs credentials.
Places up to two ephemeral cache breakpoints:
1. End of ``system`` (Tier 1: instructions, characters, glossary).
2. End of the shared chapter prefix message when a conversation has >=3 messages (Tier 2).
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.error
import urllib.request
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
)
from yomiflow.infra.llm.keys import resolve_key
from yomiflow.infra.llm.profiles import ModelPrice, ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Usage
from yomiflow.infra.llm.vendor_text import vendor_message

DEFAULT_API_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4_096


def _said(exc: urllib.error.HTTPError) -> str:
    try:
        return vendor_message(exc.read(64_000))
    except http.client.HTTPException, OSError, ValueError:
        return ""  # the body broke off: the status alone still says enough


def _cache_control(long_ttl: bool) -> dict[str, str]:
    if long_ttl:
        return {"type": "ephemeral", "ttl": "1h"}
    return {"type": "ephemeral"}


def build_payload(request: LLMRequest, *, long_ttl: bool = False) -> dict[str, Any]:
    """Build the Anthropic Messages JSON payload with Tier 1 + Tier 2 cache breakpoints."""
    system_text = "\n\n".join(m.content for m in request.messages if m.role == "system")
    conv = [m for m in request.messages if m.role != "system"]
    messages: list[dict[str, Any]] = []
    # Cache breakpoint 2: the shared chapter message (first user turn in a >=3-turn session).
    cache_chapter = len(conv) >= 3 and conv[0].role == "user"
    for idx, m in enumerate(conv):
        if idx == 0 and cache_chapter:
            messages.append(
                {
                    "role": m.role,
                    "content": [
                        {
                            "type": "text",
                            "text": m.content,
                            "cache_control": _cache_control(long_ttl),
                        }
                    ],
                }
            )
        else:
            messages.append({"role": m.role, "content": m.content})
    payload: dict[str, Any] = {
        "model": request.model,
        "max_tokens": request.max_output_tokens or DEFAULT_MAX_TOKENS,
        "messages": messages,
    }
    if system_text:
        payload["system"] = [
            {
                "type": "text",
                "text": system_text,
                "cache_control": _cache_control(long_ttl),
            }
        ]
    if request.temperature is not None:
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


_OPENER = urllib.request.build_opener(_NoRedirectHandler)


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
        req = urllib.request.Request(self._url, data=body, headers=headers, method="POST")
        with _OPENER.open(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8")
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ProviderError(f"{self.name}: phản hồi JSON không hợp lệ")
        return parsed

    def complete(self, request: LLMRequest) -> LLMResult:
        payload = build_payload(request, long_ttl=self.profile.long_cache_ttl)
        headers = {
            "content-type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            **self.profile.headers,
        }
        timeout_s = float(self.profile.request_timeout())
        started = time.monotonic()
        try:
            data = self._post(payload, headers, timeout_s)
        except urllib.error.HTTPError as exc:
            said = _said(exc)
            if exc.code == 429:
                raise RateLimitError(
                    f"{self.name}: đang bị giới hạn tốc độ (HTTP 429){quoted(said)}"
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
        latency = int((time.monotonic() - started) * 1000)
        return _parse_response(self.name, request, data, latency)
