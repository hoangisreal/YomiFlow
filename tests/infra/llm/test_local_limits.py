"""timeout_s and max_parallel reach OpenAI-compatible providers; a local server gets one
request at a time unless told otherwise."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import openai
import pytest

from yomiflow.infra.llm.acp import ACPProvider
from yomiflow.infra.llm.base import Provider
from yomiflow.infra.llm.cli import CLIProvider, Completed
from yomiflow.infra.llm.openai_compat import CONNECT_TIMEOUT_S, OpenAICompatProvider, make_client
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message, Usage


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
    """Counts how many requests are in flight at once. Each waits for ``wanted`` of them to
    arrive, however slowly the threads start, then a little longer for one too many."""

    def __init__(self, wanted: int) -> None:
        self.wanted = wanted
        self.now = 0
        self.most = 0
        self._came = threading.Condition()
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **_kwargs: Any) -> Any:
        with self._came:
            self.now += 1
            self.most = max(self.most, self.now)
            self._came.notify_all()
            self._came.wait_for(lambda: self.most >= self.wanted, timeout=5)
        time.sleep(0.05)
        with self._came:
            self.now -= 1
        message = SimpleNamespace(content="ok")
        return SimpleNamespace(
            choices=[SimpleNamespace(finish_reason="stop", message=message)],
            usage=None,
            model="m",
        )


def _run_together(provider: Provider, workers: int = 4) -> None:
    request = LLMRequest(model="m", messages=(Message(role="user", content="hi"),))
    runner = LLMRunner(provider)  # it is what waits for a turn
    threads = [
        threading.Thread(target=runner.complete, args=(request,), kwargs={"purpose": "t"})
        for _ in range(workers)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def _most_at_once(profile: ProviderProfile, wanted: int) -> int:
    client = _SlowClient(wanted)
    _run_together(OpenAICompatProvider(profile, client=client))
    return client.most


def _most_cli_runs(profile: ProviderProfile, wanted: int) -> int:
    client = _SlowClient(wanted)

    def run(*_args: Any) -> Completed:
        client.chat.completions.create()
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": "ok"}}
        return Completed(0, json.dumps(event), "")

    _run_together(CLIProvider(profile, runner=run, env={}))
    return client.most


def _most_agent_turns(profile: ProviderProfile, wanted: int) -> int:
    client = _SlowClient(wanted)

    def ask(_job: Any) -> Any:
        client.chat.completions.create()
        return SimpleNamespace(
            text="[1] ok", usage=Usage(input_tokens=1, output_tokens=1), session_id="s"
        )

    class Agent(ACPProvider):
        def _take(self, holds: str) -> Any:
            return SimpleNamespace(
                sessions={}, ask=ask, keep=lambda *_a: None, close=lambda: None, alive=True
            )

    _run_together(Agent(profile, env={}))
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
    assert _most_at_once(profile, expected) == expected


@pytest.mark.parametrize(
    ("most", "profile"),
    [
        (_most_at_once, _local("changed-local")),
        (_most_cli_runs, PRESETS["codex-cli"].model_copy(update={"name": "changed-cli"})),
        (_most_agent_turns, PRESETS["agy"].model_copy(update={"name": "changed-acp"})),
    ],
)
def test_a_changed_max_parallel_takes_effect_without_a_restart(
    most: Callable[[ProviderProfile, int], int], profile: ProviderProfile
) -> None:
    for limit in (1, 4, 2):
        assert most(profile.model_copy(update={"max_parallel": limit}), limit) == limit


def test_jobs_of_one_provider_share_its_limit() -> None:
    client = _SlowClient(1)
    profile = _local("shared", max_parallel=1)
    jobs = [OpenAICompatProvider(profile, client=client) for _ in range(2)]
    threads = [threading.Thread(target=_run_together, args=(job, 2)) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert client.most == 1
