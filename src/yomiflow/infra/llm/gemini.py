"""Gemini adapter over the official google-genai SDK.

``gemini-3.8-flash`` rejects ``thinking_level="minimal"`` (model page, checked 2026-12-06), so
"off" maps to the lowest accepted level. Implicit caching shows up as
``usage_metadata.cached_content_token_count``. Thought tokens are billed as output but are not part
of ``candidates_token_count``, so output = candidates + thoughts.
"""

import importlib
import logging
import time
from typing import Any

from google import genai
from google.genai import errors, types

from yomiflow.infra.llm.errors import (
    ConnectionLostError,
    RateLimitError,
    RefusalError,
    TransientError,
    TruncatedError,
    http_error,
    quoted,
)
from yomiflow.infra.llm.keys import resolve_key
from yomiflow.infra.llm.profiles import PRESETS, ModelPrice, ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Usage
from yomiflow.infra.llm.vendor_text import vendor_message

logger = logging.getLogger(__name__)

_THINKING_LEVEL = {
    "off": types.ThinkingLevel.LOW,
    "low": types.ThinkingLevel.LOW,
    "medium": types.ThinkingLevel.MEDIUM,
    "high": types.ThinkingLevel.HIGH,
}
_REFUSALS = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "RECITATION", "SPII"}
# A long scene can take minutes; without a timeout a dead connection hangs the job forever. The
# profile's ``timeout_s`` replaces it.
TIMEOUT_MS = 300_000
# Opening a connection takes a second at most when the network is there. The SDK sends one
# timeout for the whole request, which httpx also uses for the connect phase, so a network that
# drops packets silently would cost 5 minutes per try before the run could say it is offline.
CONNECT_TIMEOUT_S = 10.0


def _short_connect(request: Any) -> None:
    """httpx request hook: cap the connect phase, keep the SDK's read/write/pool timeouts."""
    timeout = request.extensions.get("timeout")
    if not isinstance(timeout, dict):
        return
    connect = timeout.get("connect")
    if connect is None or connect > CONNECT_TIMEOUT_S:
        request.extensions["timeout"] = {**timeout, "connect": CONNECT_TIMEOUT_S}


def _transport_errors(kind: str = "TransportError") -> tuple[type[Exception], ...]:
    """Connection/timeout errors of the HTTP layer the SDK uses (httpx2 now, httpx before).

    They are not ``genai.errors`` and would escape as unexpected exceptions instead of being
    retried.
    """
    found: list[type[Exception]] = []
    for name in ("httpx2", "httpx"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        found.append(getattr(module, kind))
    return tuple(found)


_TRANSPORT_ERRORS = _transport_errors()
# A slow answer is not a lost network.
_TIMEOUT_ERRORS = _transport_errors("TimeoutException")
# The connection never opened (DNS, refused, connect timeout, a proxy that refused the
# tunnel): the network is not there.
_NO_CONNECTION_ERRORS = (
    _transport_errors("ConnectError")
    + _transport_errors("ConnectTimeout")
    + _transport_errors("ProxyError")
)


class GeminiProvider:
    name = "gemini"

    def __init__(
        self, *, client: Any | None = None, profile: ProviderProfile | None = None
    ) -> None:
        self.profile = profile or PRESETS["gemini"]
        self.name = self.profile.name
        if client is None:
            key = resolve_key(self.profile.api_key_env, self.profile.api_key_cmd, who=self.name)
            client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(
                    timeout=(self.profile.timeout_s or 0) * 1000 or TIMEOUT_MS,
                    client_args={"event_hooks": {"request": [_short_connect]}},
                ),
            )
        self._client = client

    @property
    def prices(self) -> dict[str, ModelPrice]:
        return self.profile.prices

    def complete(self, request: LLMRequest) -> LLMResult:
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        contents = [
            types.Content(
                role="model" if m.role == "assistant" else "user",
                parts=[types.Part(text=m.content)],
            )
            for m in request.messages
            if m.role != "system"
        ]
        config = types.GenerateContentConfig(
            system_instruction=system or None,
            temperature=request.temperature,
            max_output_tokens=request.max_output_tokens,
            thinking_config=types.ThinkingConfig(thinking_level=_THINKING_LEVEL[request.thinking]),
            response_mime_type="application/json" if request.json_mode else None,
        )
        started = time.monotonic()
        try:
            resp = self._client.models.generate_content(
                model=request.model, contents=contents, config=config
            )
        except errors.ClientError as exc:
            said = vendor_message(exc.message)
            if exc.code == 429:
                raise RateLimitError(
                    f"gemini: đang bị giới hạn tốc độ (HTTP 429){quoted(said)}"
                ) from exc
            # No chained cause: the vendor message may quote part of the key.
            raise http_error(self.name, exc.code, said) from None
        except errors.ServerError as exc:
            raise TransientError(
                f"gemini: máy chủ bận (HTTP {exc.code}){quoted(vendor_message(exc.message))}"
            ) from exc
        except _NO_CONNECTION_ERRORS:
            # The connection never opened: a lost network, not a slow answer.
            raise ConnectionLostError(
                "không kết nối được tới gemini: mất mạng, bị chặn hoặc máy chủ không phản hồi"
            ) from None
        except _TIMEOUT_ERRORS:
            raise TransientError("gemini: trả lời quá chậm") from None
        except _TRANSPORT_ERRORS:
            # Opened, then broke: the server was there, so the full retries.
            raise TransientError("gemini: kết nối bị ngắt giữa chừng") from None
        latency = int((time.monotonic() - started) * 1000)
        um = resp.usage_metadata
        prompt = int(getattr(um, "prompt_token_count", 0) or 0)
        hit = int(getattr(um, "cached_content_token_count", 0) or 0)
        thoughts = int(getattr(um, "thoughts_token_count", 0) or 0)
        usage = Usage(
            input_tokens=prompt,
            cache_hit_tokens=hit,
            cache_miss_tokens=max(prompt - hit, 0),
            # Same meaning as OpenAI's completion_tokens: everything billed as output.
            output_tokens=int(getattr(um, "candidates_token_count", 0) or 0) + thoughts,
            reasoning_tokens=thoughts,
        )
        feedback = getattr(resp, "prompt_feedback", None)
        if feedback is not None and getattr(feedback, "block_reason", None):
            raise RefusalError("gemini chặn yêu cầu này", usage)
        candidates = resp.candidates or []
        if not candidates:
            raise RefusalError("gemini không trả về câu trả lời nào", usage)
        cand = candidates[0]
        finish = str(getattr(cand.finish_reason, "name", cand.finish_reason or "")) or None
        if finish in _REFUSALS:
            raise RefusalError(f"gemini dừng vì {finish}", usage)
        if finish == "MAX_TOKENS":
            raise TruncatedError("câu trả lời của gemini chạm giới hạn max_output_tokens", usage)
        parts = cand.content.parts if cand.content and cand.content.parts else []
        text = "".join(p.text or "" for p in parts if not p.thought)
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=text,
            usage=usage,
            finish_reason=finish,
            latency_ms=latency,
        )
