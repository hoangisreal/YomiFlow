"""One live Codex for a run (llm/codex_server.py), against a scripted ``codex`` over real stdio."""

from __future__ import annotations

import gc
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from support.paths import REPO_ROOT

from yomiflow.infra.llm.cli import (
    CLIProvider,
    Completed,
    QuotaExhaustedError,
    child_env,
    without_unknown,
)
from yomiflow.infra.llm.codex_server import MAX_THREADS, CodexSessions
from yomiflow.infra.llm.errors import AccountError, RequestRejectedError, TransientError
from yomiflow.infra.llm.profiles import PRESETS
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.shared.errors import code_of

FAKE = REPO_ROOT / "tests" / "support" / "fake_codex_server.py"
SYSTEM = Message(role="system", content="SYS rules")


def _provider(tmp_path: Path, behaviour: str = "ok", **profile: Any) -> CLIProvider:
    args = [str(FAKE), behaviour, str(tmp_path / "log.jsonl")]
    update = {"binary": sys.executable, "args": args, **profile}
    return CLIProvider(PRESETS["codex-cli"].model_copy(update=update))


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    lines = (tmp_path / "log.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines]


def _sent(tmp_path: Path, method: str) -> list[dict[str, Any]]:
    return [m["params"] for m in _log(tmp_path) if m.get("method") == method]


def _req(*turns: str, **kw: Any) -> LLMRequest:
    roles = ("user", "assistant")
    messages = [Message(role=roles[i % 2], content=t) for i, t in enumerate(turns)]  # type: ignore[arg-type]
    return LLMRequest(model="gpt-x", messages=(SYSTEM, *messages), **kw)


def test_the_next_scene_continues_the_thread_and_sends_only_its_ask(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    first = provider.complete(_req("chapter", "Đã đọc.", "scene 1"))
    assert first.text == "answer to scene 1"
    # The engine replays the lines it stored: the same words, not always the same layout.
    stored = f"```\n{first.text} ⟦1#0 A>B tớ/cậu⟧\n```"
    second = provider.complete(_req("chapter", "Đã đọc.", "scene 1", stored, "scene 2"))
    assert second.text == "answer to scene 2"
    # Usage is what this turn took, not the thread's running total.
    assert (second.usage.input_tokens, second.usage.cache_hit_tokens) == (100, 80)
    assert (second.usage.cache_miss_tokens, second.usage.output_tokens) == (20, 7)

    [thread] = _sent(tmp_path, "thread/start")
    assert thread["developerInstructions"] == "SYS rules" and thread["model"] == "gpt-x"
    assert thread["ephemeral"] and thread["sandbox"] == "read-only"
    assert "baseInstructions" not in thread  # Codex keeps its own system prompt (ADR-0009)
    [given] = _sent(tmp_path, "thread/inject_items")
    assert [i["role"] for i in given["items"]] == ["user", "assistant"]
    asks = [t["input"][0]["text"] for t in _sent(tmp_path, "turn/start")]
    assert [a.splitlines()[0] for a in asks] == ["scene 1", "scene 2"]
    assert {t["effort"] for t in _sent(tmp_path, "turn/start")} == {"low"}  # thinking off


def test_another_history_opens_a_new_thread_holding_it(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    provider.complete(_req("chapter", "Đã đọc.", "scene 1"))
    # The stored answer was repaired since: the live thread no longer says the same.
    provider.complete(_req("chapter", "Đã đọc.", "scene 1", "repaired answer", "scene 2"))
    assert len(_sent(tmp_path, "thread/start")) == 2
    items = _sent(tmp_path, "thread/inject_items")[-1]["items"]
    assert items[-1]["content"] == [{"type": "output_text", "text": "repaired answer"}]


def test_parallel_chapters_get_threads_of_their_own(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "slow", max_parallel=2, name="codex-parallel")
    with ThreadPoolExecutor(2) as pool:
        asks = [_req("same chapter", "Đã đọc.", "scene 1")] * 2
        assert [r.text for r in pool.map(provider.complete, asks)] == ["answer to scene 1"] * 2
    assert len({t["threadId"] for t in _sent(tmp_path, "turn/start")}) == 2


def test_the_longest_unused_thread_is_let_go(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    for n in range(MAX_THREADS + 2):
        provider.complete(_req(f"ask {n}"))
    gone = [p["threadId"] for p in _sent(tmp_path, "thread/unsubscribe")]
    assert gone == ["thread-1", "thread-2"]


@pytest.mark.parametrize(
    ("behaviour", "kind"),
    [
        ("quota", QuotaExhaustedError),
        ("logged-out", AccountError),
        ("busy", TransientError),
        ("too-long", RequestRejectedError),
    ],
)
def test_codex_errors_keep_their_meaning(
    tmp_path: Path, behaviour: str, kind: type[Exception]
) -> None:
    with pytest.raises(kind):
        _provider(tmp_path, behaviour).complete(_req("x"))


def test_a_codex_that_dies_is_started_again_by_the_next_call(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "dies")
    for _ in range(2):
        with pytest.raises(TransientError, match="out of memory"):
            provider.complete(_req("x"))
    assert len([m for m in _log(tmp_path) if "start" in m]) == 2


def test_a_codex_that_died_leaves_nothing_behind(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "dies")
    left = []
    for _ in range(3):
        with pytest.raises(TransientError):
            provider.complete(_req("x"))
        assert provider._sessions is not None and provider._sessions._server is not None
        left.append(provider._sessions._server)
    *replaced, _last = left
    assert not any(Path(server.cwd).exists() for server in replaced)
    for server in replaced:
        server._writer.join(timeout=5)
        assert not server._writer.is_alive()


def test_a_codex_that_stops_reading_does_not_hang_the_run(tmp_path: Path) -> None:
    base = [sys.executable, str(FAKE), "deaf", str(tmp_path / "log.jsonl")]
    live = CodexSessions(base, [], child_env())
    started = time.monotonic()
    with pytest.raises(TransientError):
        live.complete(_req("x" * 400_000), timeout=0.5)  # more than a pipe holds
    assert time.monotonic() - started < 15
    assert live._server is not None and live._server._proc.wait(timeout=5) is not None


def test_a_turn_without_an_answer_is_interrupted(tmp_path: Path) -> None:
    base = [sys.executable, str(FAKE), "silent", str(tmp_path / "log.jsonl")]
    live = CodexSessions(base, [], child_env())
    with pytest.raises(TransientError) as err:
        live.complete(_req("x"), timeout=0.3)
    assert (code_of(err.value) or ("",))[0] == "llm_timeout"
    assert _sent(tmp_path, "turn/interrupt")


def test_a_switch_this_version_does_not_know_is_left_out(tmp_path: Path) -> None:
    provider = _provider(tmp_path, "renamed")
    assert provider.complete(_req("x")).text == "answer to x"
    starts = [m["start"] for m in _log(tmp_path) if "start" in m]
    assert len(starts) == 2 and "features.goals=false" not in starts[1]
    assert "features.apps=false" in starts[1]
    # The user's own MCP servers stay out of a book's requests.
    assert "mcp_servers.notes.enabled=false" in starts[1]


@pytest.mark.parametrize("behaviour", ["too-old", "no-inject"])
def test_an_older_codex_falls_back_to_exec(
    tmp_path: Path, behaviour: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _provider(tmp_path, behaviour)
    asked: list[list[str]] = []

    def run(argv: list[str], _stdin: str, _cwd: Path, *_rest: Any) -> Completed:
        asked.append(argv)
        event = {"type": "item.completed", "item": {"type": "agent_message", "text": "[1] A"}}
        return Completed(0, json.dumps(event), "")

    monkeypatch.setattr(provider, "_run", run)
    for _ in range(2):
        assert provider.complete(_req("chapter", "Đã đọc.", "scene 1")).text == "[1] A"
    assert len(asked) == 2 and "exec" in asked[0]
    assert len([m for m in _log(tmp_path) if "start" in m]) == 1  # tried once, not per call


def test_the_process_ends_with_its_provider(tmp_path: Path) -> None:
    provider = _provider(tmp_path)
    provider.complete(_req("x"))
    assert provider._sessions is not None and provider._sessions._server is not None
    process = provider._sessions._server._proc
    assert process.poll() is None
    del provider
    gc.collect()
    for _ in range(50):
        if process.poll() is not None:
            break
        time.sleep(0.05)
    assert process.poll() == 0


def test_only_a_known_switch_is_dropped() -> None:
    said = "Error: unknown configuration field `a.b` for -c/--config."
    assert without_unknown(["a.b=1", "c=2"], said) == ["c=2"]
    assert without_unknown(["c=2"], said) is None  # not ours: do not start over for ever
    assert without_unknown(["c=2"], "boom") is None
