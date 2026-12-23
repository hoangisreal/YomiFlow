"""A 200 reply that is not a chat completion: a web page behind a wrong Base URL, or cut JSON."""

import json
from collections.abc import Callable
from pathlib import Path

import httpx2  # the transport the openai SDK uses
import pytest
from fastapi.testclient import TestClient

from yomiflow.infra.llm import openai_compat
from yomiflow.infra.llm.errors import FatalProviderError, ProviderError, TransientError
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider, make_client
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases.config import Settings

PROFILE = ProviderProfile(name="gw", base_url="https://gw.example")
REQ = LLMRequest(model="m", messages=(Message(role="user", content="Hello"),))
GOOD = json.dumps(
    {
        "id": "c1",
        "object": "chat.completion",
        "created": 0,
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "xin chào"},
            }
        ],
    },
    ensure_ascii=False,
).encode()
PAGE = b"<!doctype html><html><body>Sign in</body></html>"
# Cut inside a string, and inside the two bytes of the "à" of "chào".
CUT = [GOOD[:60], GOOD[: GOOD.index("à".encode()) + 1], b""]


def _provider(*replies: tuple[bytes, str]) -> tuple[OpenAICompatProvider, list[int]]:
    """Answers with each (body, content type) in turn, then the last one again."""
    calls: list[int] = []

    def handler(_request: httpx2.Request) -> httpx2.Response:
        body, kind = replies[min(len(calls), len(replies) - 1)]
        calls.append(1)
        return httpx2.Response(200, content=body, headers={"content-type": kind})

    http = httpx2.Client(transport=httpx2.MockTransport(handler))
    return OpenAICompatProvider(PROFILE, client=make_client(PROFILE, "k", http_client=http)), calls


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (PAGE, "text/html"),
        (PAGE, "application/json"),  # a proxy that mislabels its page
        (b"[]", "application/json"),
        (b"null", "application/json"),
        (b'{"choices": [{"text": "old completions API"}]}', "application/json"),
        (b'{"choices": "none"}', "application/json"),
    ],
)
def test_a_reply_that_is_not_a_completion_names_the_base_url(body: bytes, kind: str) -> None:
    provider, calls = _provider((body, kind))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    with pytest.raises(FatalProviderError, match=r"gw.*Base URL.*/v1") as err:
        runner.complete(REQ, purpose="t")
    assert code_of(err.value) == ("llm_not_openai", {"conn": "gw"})
    assert "Sign in" not in str(err.value)
    assert len(calls) == 1  # the address will not answer better the next time


@pytest.mark.parametrize("body", CUT)
def test_cut_json_is_retried(body: bytes) -> None:
    provider, calls = _provider((body, "application/json"), (GOOD, "application/json"))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(REQ, purpose="t").text == "xin chào"
    assert len(calls) == 2


def test_json_cut_every_time_ends_as_a_transient_error_without_the_reply() -> None:
    provider, _calls = _provider((CUT[1], "application/json"))
    with pytest.raises(TransientError, match="gw") as err:
        provider.complete(REQ)
    # The decode error holds the whole reply (book text): it must not be chained into a log.
    assert err.value.__cause__ is None and err.value.__suppress_context__


@pytest.mark.parametrize(("body", "kind"), [(PAGE, "text/html"), (CUT[0], "application/json")])
def test_the_probe_route_answers_in_its_normal_shape(
    body: bytes, kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake(
        profile: ProviderProfile, key: str, *, _make: Callable[..., object] = make_client
    ) -> object:
        reply = httpx2.Response(200, content=body, headers={"content-type": kind})
        http = httpx2.Client(transport=httpx2.MockTransport(lambda _r: reply))
        return _make(profile, key, http_client=http)

    monkeypatch.setattr(openai_compat, "make_client", fake)
    monkeypatch.setattr(RetryPolicy, "delay", lambda *_a: 0.0)
    gw = PROFILE.model_copy(update={"requires_key": False})
    settings = Settings(data_dir=tmp_path / "d", providers={**PRESETS, "gw": gw})
    app = create_app(settings.all_on("gw", "m"))
    with TestClient(base_url="http://localhost", app=app, raise_server_exceptions=False) as client:
        reply = client.post("/api/v1/probe", json={})
    assert reply.status_code == 200
    view = reply.json()
    assert (view["ok"], view["model"]) == (False, "gw:m")
    assert view["problem"].startswith("gw: ") and "Error" not in view["problem"]


def test_a_completion_is_still_read() -> None:
    provider, _calls = _provider((GOOD, "application/json"))
    result: LLMResult = provider.complete(REQ)
    assert result.text == "xin chào"
    empty, _calls = _provider((b'{"choices": []}', "application/json"))
    with pytest.raises(ProviderError, match="choices"):  # a gateway's upstream trouble
        empty.complete(REQ)


@pytest.mark.parametrize("kind", ["text/plain", "text/html"])
def test_an_empty_reply_is_retried_whatever_its_type(kind: str) -> None:
    provider, calls = _provider((b"", kind), (GOOD, "application/json"))
    runner = LLMRunner(provider, retry=RetryPolicy(sleep=lambda _s: None))
    assert runner.complete(REQ, purpose="t").text == "xin chào"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "choice",
    [{"finish_reason": "error", "message": None}, {"error": {"code": 502}, "message": None}],
)
def test_an_upstream_error_inside_choices_does_not_stop_the_run(choice: dict[str, object]) -> None:
    provider, _calls = _provider((json.dumps({"choices": [choice]}).encode(), "application/json"))
    with pytest.raises(ProviderError) as err:
        provider.complete(REQ)
    assert not isinstance(err.value, FatalProviderError)


@pytest.mark.parametrize("status", [500, 502, 503, 504, 520])
def test_a_proxy_error_page_stays_transient(status: int) -> None:
    page = httpx2.Response(status, content=PAGE, headers={"content-type": "text/html"})
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _r: page))
    provider = OpenAICompatProvider(PROFILE, client=make_client(PROFILE, "k", http_client=http))
    with pytest.raises(TransientError):
        provider.complete(REQ)
