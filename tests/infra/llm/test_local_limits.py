"""timeout_s and max_parallel reach OpenAI-compatible providers; a local server gets one
request at a time unless told otherwise."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import openai
import pytest

from yomiflow.infra.llm.openai_compat import CONNECT_TIMEOUT_S, OpenAICompatProvider, make_client
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, Message


def _local(name: str, **fields: Any) -> ProviderProfile:
    return ProviderProfile(
        name=name, base_url="http://localhost:11434/v1", requires_key=False, **fields
    )


def _cloud(name: str, **fields: Any) -> ProviderProfile:
    return ProviderProfile(
        name=name, base_url="https://api.example.invalid/v1", api_key_env="X_KEY", **fields
    )


def _read_timeout(profile: ProviderProfile) -> float | None:
    timeout = make_client(profile, "k").timeout
    assert isinstance(timeout, openai.Timeout)
    return timeout.read


def test_timeout_s_reaches_the_http_client() -> None:
    assert _read_timeout(_local("t-local", timeout_s=1234)) == 1234
    assert _read_timeout(_local("t-local-default")) == 900  # a CPU model is slow
    assert _read_timeout(_cloud("t-cloud")) == 600  # unchanged for cloud APIs


def test_connecting_gives_up_long_before_a_slow_reply() -> None:
    # Offline, a connect waited out the whole read timeout before the first retry (trial
    # report 2026-12-18). A slow model still gets its full read time once connected.
    timeout = make_client(_cloud("t-cloud"), "k").timeout
    assert isinstance(timeout, openai.Timeout)
    assert timeout.connect == CONNECT_TIMEOUT_S == 10.0
    assert timeout.read == 600


class _SlowClient:
    """Counts how many requests are in flight at once."""

    def __init__(self) -> None:
        self.now = 0
        self.most = 0
        self._lock = threading.Lock()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **_kwargs: Any) -> Any:
        with self._lock:
            self.now += 1
            self.most = max(self.most, self.now)
        time.sleep(0.05)
        with self._lock:
            self.now -= 1
        message = SimpleNamespace(content="ok")
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="stop", message=message)],
            usage=None,
            model="m",
        )


def _most_at_once(profile: ProviderProfile, workers: int = 4) -> int:
    client = _SlowClient()
    provider = OpenAICompatProvider(profile, client=client)
    request = LLMRequest(model="m", messages=(Message(role="user", content="hi"),))
    threads = [threading.Thread(target=provider.complete, args=(request,)) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return client.most


@pytest.mark.parametrize(
    ("profile", "expected"),
    [
        (_local("p-local"), 1),  # default for a server on this machine
        (_local("p-local-2", max_parallel=2), 2),
        (_cloud("p-cloud"), 4),  # a cloud API: the job's concurrency decides
        (_cloud("p-cloud-1", max_parallel=1), 1),
    ],
)
def test_max_parallel_limits_requests_in_flight(profile: ProviderProfile, expected: int) -> None:
    assert _most_at_once(profile) == expected
