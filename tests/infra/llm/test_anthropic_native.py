"""Tests for the native Anthropic Messages adapter with explicit cache_control breakpoints."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from typing import Any

import pytest

from yomiflow.infra.llm.anthropic import AnthropicNativeProvider, build_payload
from yomiflow.infra.llm.base import make_provider
from yomiflow.infra.llm.errors import (
    AccountError,
    ConnectionLostError,
    RateLimitError,
    RefusalError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, Message

_PROFILE = ProviderProfile(
    name="claude-native",
    kind="anthropic",
    base_url="https://api.anthropic.com/v1",
    api_key_env="ANTHROPIC_API_KEY",
    long_cache_ttl=True,
)


def test_build_payload_sets_tier1_and_tier2_cache_breakpoints() -> None:
    req = LLMRequest(
        model="claude-sonnet-4-5",
        messages=(
            Message(role="system", content="SYS"),
            Message(role="user", content="CHAPTER"),
            Message(role="assistant", content="Đã đọc."),
            Message(role="user", content="Cảnh 1"),
        ),
        max_output_tokens=2048,
        temperature=0.5,
    )
    payload = build_payload(req, long_ttl=True)
    assert payload["system"] == [
        {"type": "text", "text": "SYS", "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    ]
    assert payload["messages"][0]["content"] == [
        {"type": "text", "text": "CHAPTER", "cache_control": {"type": "ephemeral", "ttl": "1h"}}
    ]
    assert payload["messages"][1] == {"role": "assistant", "content": "Đã đọc."}
    # The next scene resends this ask: marked, so it is read from the cache then.
    assert payload["messages"][2]["content"][0]["cache_control"] == {
        "type": "ephemeral",
        "ttl": "1h",
    }
    assert payload["max_tokens"] == 2048
    assert payload["temperature"] == 0.5


@pytest.mark.parametrize(
    ("model", "level", "fields"),
    [
        ("claude-sonnet-4-5-20250929", "high", {}),
        ("claude-sonnet-4-20250514", "off", {}),
        ("claude-opus-4-8", "off", {"thinking": {"type": "disabled"}}),
        ("claude-haiku-5-5", "off", {"thinking": {"type": "disabled"}}),
        ("claude-sonnet-5-5", "off", {"thinking": {"type": "between_tools"}}),
        ("claude-opus-5-6", "off", {"output_config": {"effort": "low"}}),
        (
            "claude-sonnet-5-6",
            "high",
            {"thinking": {"type": "adaptive"}, "output_config": {"effort": "high"}},
        ),
    ],
)
def test_each_model_gets_only_the_thinking_fields_it_accepts(
    model: str, level: Any, fields: dict[str, Any]
) -> None:
    ask = Message(role="user", content="ONE")
    payload = build_payload(
        LLMRequest(
            model=model, messages=(ask,), thinking=level, temperature=0.3, max_output_tokens=1000
        )
    )
    given = {k: payload[k] for k in ("thinking", "output_config") if k in payload}
    assert given == fields
    # From 4.7 on any temperature but the default is an HTTP 400.
    assert ("temperature" in payload) == (fields == {})
    # Thinking counts toward the limit: a model that thinks gets room for it.
    thinks = "output_config" in fields
    assert payload["max_tokens"] == (9_000 if thinks else 1_000)


def test_the_preset_is_native_and_lists_models(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = AnthropicNativeProvider(PRESETS["anthropic"], api_key="sk-secret-value")
    asked: list[urllib.request.Request] = []

    def send(req: urllib.request.Request, _timeout: float) -> dict[str, Any]:
        asked.append(req)
        return {"data": [{"id": "claude-b"}, {"id": "claude-a"}]}

    monkeypatch.setattr(provider, "_send", send)
    assert provider.list_models() == ["claude-a", "claude-b"]
    assert asked[0].full_url == "https://api.anthropic.com/v1/models?limit=1000"
    assert asked[0].get_header("X-api-key") == "sk-secret-value"


def test_build_payload_single_turn_skips_chapter_breakpoint() -> None:
    req = LLMRequest(
        model="claude-sonnet-4-5",
        messages=(Message(role="system", content="SYS"), Message(role="user", content="ONE")),
    )
    payload = build_payload(req, long_ttl=False)
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"] == [{"role": "user", "content": "ONE"}]


def test_complete_parses_cache_usage_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = AnthropicNativeProvider(_PROFILE, api_key="sk-secret-value")
    req = LLMRequest(
        model="claude-sonnet-4-5",
        messages=(Message(role="system", content="S"), Message(role="user", content="U")),
    )
    sent_headers: dict[str, str] = {}

    def ok_post(
        _payload: dict[str, Any], headers: dict[str, str], _timeout: float
    ) -> dict[str, Any]:
        sent_headers.update(headers)
        return {
            "model": "claude-sonnet-4-5",
            "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "Chào."}],
            "usage": {
                "input_tokens": 100,
                "cache_read_input_tokens": 800,
                "cache_creation_input_tokens": 200,
                "output_tokens": 50,
            },
        }

    monkeypatch.setattr(provider, "_post", ok_post)
    res = provider.complete(req)
    assert sent_headers["x-api-key"] == "sk-secret-value"
    assert res.text == "Chào."
    assert res.usage.input_tokens == 1100
    assert res.usage.cache_hit_tokens == 800
    assert res.usage.cache_write_tokens == 200
    assert res.usage.cache_miss_tokens == 100
    assert res.usage.output_tokens == 50

    monkeypatch.setattr(
        provider,
        "_post",
        lambda *_a: {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "cut"}]},
    )
    with pytest.raises(TruncatedError) as trunc:
        provider.complete(req)
    assert trunc.value.partial_text == "cut"

    monkeypatch.setattr(provider, "_post", lambda *_a: {"stop_reason": "refusal", "content": []})
    with pytest.raises(RefusalError):
        provider.complete(req)

    def http_err(code: int) -> None:
        raise urllib.error.HTTPError(
            "https://api.anthropic.com/v1/messages",
            code,
            "sk-secret-value",
            {},  # type: ignore[arg-type]
            io.BytesIO(b""),
        )

    for code, exc_cls in (
        (429, RateLimitError),
        (503, TransientError),
        (401, AccountError),
    ):
        monkeypatch.setattr(provider, "_post", lambda *_a, c=code: http_err(c))
        with pytest.raises(exc_cls) as err:
            provider.complete(req)
        assert "sk-secret-value" not in str(err.value)

    def raise_url(*_a: Any) -> dict[str, Any]:
        raise urllib.error.URLError("down")

    monkeypatch.setattr(provider, "_post", raise_url)
    with pytest.raises(ConnectionLostError):
        provider.complete(req)

    def raise_timeout(*_a: Any) -> dict[str, Any]:
        raise TimeoutError("slow")

    monkeypatch.setattr(provider, "_post", raise_timeout)
    with pytest.raises(TransientError):
        provider.complete(req)


def test_make_provider_dispatches_anthropic(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-env")
    p = make_provider("claude-native", {"claude-native": _PROFILE})
    assert isinstance(p, AnthropicNativeProvider)


def test_anthropic_transport_redirects_and_decode_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import http.client
    import json

    from yomiflow.infra.llm.anthropic import _NoRedirectHandler
    from yomiflow.infra.llm.errors import ProviderError

    insecure = _PROFILE.model_copy(update={"base_url": "http://example.com/v1"})
    with pytest.raises(ProviderError, match="http thường"):
        AnthropicNativeProvider(insecure, api_key="sk-test")

    handler = _NoRedirectHandler()
    import urllib.request

    r = urllib.request.Request("https://api.anthropic.com/v1/messages", headers={"x-api-key": "k"})
    with pytest.raises(urllib.error.HTTPError) as redir:
        handler.redirect_request(r, io.BytesIO(b""), 302, "Found", {}, "http://evil.example/")
    assert redir.value.code == 302

    provider = AnthropicNativeProvider(_PROFILE, api_key="sk-secret")
    req = LLMRequest(
        model="claude-sonnet-4-5",
        messages=(Message(role="user", content="hi"),),
    )

    def raise_incomplete(*_a: Any) -> dict[str, Any]:
        raise http.client.IncompleteRead(b"part")

    monkeypatch.setattr(provider, "_post", raise_incomplete)
    with pytest.raises(TransientError):
        provider.complete(req)

    def raise_bad_json(*_a: Any) -> dict[str, Any]:
        raise json.JSONDecodeError("bad", "{", 0)

    monkeypatch.setattr(provider, "_post", raise_bad_json)
    with pytest.raises(ProviderError):
        provider.complete(req)
