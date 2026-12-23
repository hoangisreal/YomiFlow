"""Subscription CLI providers (llm/cli.py), tested with a fake subprocess: no CLI is run."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from yomiflow.infra.llm.base import make_provider
from yomiflow.infra.llm.cli import (
    ANSWER_FILE,
    CLIProvider,
    Completed,
    QuotaExhaustedError,
    child_env,
    flatten,
    run_subprocess,
)
from yomiflow.infra.llm.errors import FatalProviderError, ProviderError, TransientError
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest, Message

# A launcher that starts the real worker and waits, as npm's `codex` shim does with the binary.
_SHIM = """
import subprocess, sys, time
worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
with open(sys.argv[1] + ".tmp", "w") as f:
    f.write(str(worker.pid))
__import__("os").replace(sys.argv[1] + ".tmp", sys.argv[1])  # never seen half-written
time.sleep(60)
"""


@pytest.mark.skipif(os.name != "posix", reason="process groups; Windows uses taskkill /T")
def test_a_timed_out_cli_takes_its_whole_process_tree_down(tmp_path: Path) -> None:
    # Killing only the shim left the worker running (and spending plan quota) after a timeout.
    shim, pid_file = tmp_path / "shim.py", tmp_path / "worker.pid"
    shim.write_text(_SHIM, encoding="utf-8")
    argv = [sys.executable, str(shim), str(pid_file)]
    with pytest.raises(TransientError):
        run_subprocess(argv, "", tmp_path, dict(os.environ), timeout=5)  # room to start
    _assert_gone(int(pid_file.read_text()))


@pytest.mark.skipif(os.name != "posix", reason="process groups; Windows uses taskkill /T")
def test_ctrl_c_takes_the_cli_tree_down_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # In its own session the child no longer gets the terminal's SIGINT: we must kill it.
    shim, pid_file = tmp_path / "shim.py", tmp_path / "worker.pid"
    shim.write_text(_SHIM, encoding="utf-8")
    argv = [sys.executable, str(shim), str(pid_file)]
    stop, waiting = threading.Event(), threading.Event()
    communicate = subprocess.Popen.communicate

    def tracked(proc: subprocess.Popen[str], *args: Any, **kwargs: Any) -> tuple[str, str]:
        waiting.set()
        return communicate(proc, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "communicate", tracked)

    def interrupt_once_the_worker_runs() -> None:
        # A fixed delay raced the shim on a loaded machine: wait for the worker's pid instead,
        # and for the parent, which a busy runner can leave behind just after the fork.
        deadline = time.monotonic() + 30
        while not stop.is_set() and time.monotonic() < deadline:
            if waiting.is_set() and pid_file.exists() and pid_file.read_text():
                os.kill(os.getpid(), signal.SIGINT)
                return
            time.sleep(0.05)

    threading.Thread(target=interrupt_once_the_worker_runs, daemon=True).start()
    try:
        with pytest.raises(KeyboardInterrupt):
            run_subprocess(argv, "", tmp_path, dict(os.environ), timeout=60)
    finally:
        stop.set()
    _assert_gone(int(pid_file.read_text()))


def _assert_gone(pid: int) -> None:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _alive(pid):
        time.sleep(0.05)
    assert not _alive(pid)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A killed child of a dead parent can linger as a zombie until init reaps it.
    stat = Path(f"/proc/{pid}/stat")
    if not stat.exists():
        return True
    try:
        return not stat.read_text().split(") ", 1)[1].startswith("Z")
    except FileNotFoundError, ProcessLookupError:
        return False


def _req(model: str = "default", **kw: object) -> LLMRequest:
    return LLMRequest(
        model=model,
        messages=(
            Message(role="system", content="SYS rules"),
            Message(role="user", content="chapter text"),
            Message(role="assistant", content="Đã đọc."),
            Message(role="user", content="Dịch các đoạn: [1]"),
        ),
        **kw,  # type: ignore[arg-type]
    )


class Fake:
    def __init__(self, reply: Completed, write: dict[str, str] | None = None) -> None:
        self.reply = reply
        self.write = write or {}
        self.calls: list[tuple[list[str], str, Path, dict[str, str]]] = []
        self.files: dict[str, str] = {}

    def __call__(
        self, argv: list[str], stdin: str, cwd: Path, env: dict[str, str], timeout: float
    ) -> Completed:
        self.calls.append((argv, stdin, cwd, env))
        self.files = {p.name: p.read_text(encoding="utf-8") for p in cwd.iterdir()}
        for name, text in self.write.items():
            (cwd / name).write_text(text, encoding="utf-8")
        return self.reply


def _provider(name: str, fake: Fake, env: dict[str, str] | None = None) -> CLIProvider:
    return CLIProvider(PRESETS[name], runner=fake, env=env or {"PATH": "/usr/bin"})


def test_flatten_keeps_history_as_context_and_ends_with_current_ask() -> None:
    system, task = flatten(_req().messages, json_mode=True)
    assert system == "SYS rules"
    assert task.index("chapter text") < task.index("# Yêu cầu hiện tại")
    assert task.rstrip().endswith("Chỉ trả về một đối tượng JSON hợp lệ.")


def test_child_env_drops_keys_and_endpoint_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yomiflow.infra.llm.cli._WINDOWS", False)  # Windows adds SYSTEMROOT/WINDIR
    env = child_env(
        {
            "PATH": "/bin",
            "ANTHROPIC_API_KEY": "k",
            "OPENAI_BASE_URL": "http://proxy",
            "ANTHROPIC_AUTH_TOKEN": "t",
            "CLAUDE_CODE_OAUTH_TOKEN": "own-login",
        }
    )
    assert env == {"PATH": "/bin", "CLAUDE_CODE_OAUTH_TOKEN": "own-login"}


def test_child_env_on_windows_keeps_systemroot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without SystemRoot a Windows child cannot load Winsock, so asyncio fails to import."""
    monkeypatch.setattr("yomiflow.infra.llm.cli._WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.delenv("WINDIR", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-copied")
    env = child_env({"PATH": "/bin"})
    assert env == {"PATH": "/bin", "SYSTEMROOT": r"C:\Windows"}
    assert child_env({"PATH": "/bin", "SystemRoot": "D:\\W"})["SystemRoot"] == "D:\\W"
    monkeypatch.setattr("yomiflow.infra.llm.cli._WINDOWS", False)
    assert child_env({"PATH": "/bin"}) == {"PATH": "/bin"}


def test_removed_subscription_paths_are_gone() -> None:
    # Anthropic's AUP bars routing consumer plans (claude-cli); agy runs over ACP now.
    assert "claude-cli" not in PRESETS and "agy-cli" not in PRESETS
    assert PRESETS["agy"].kind == "acp"
    with pytest.raises(ValidationError):
        ProviderProfile(name="x", kind="cli", cli="claude")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ProviderProfile(name="x", kind="cli", cli="agy")  # type: ignore[arg-type]


def test_codex_logged_out_is_fatal() -> None:
    ev = {"type": "error", "message": "Not logged in. Please run codex login"}
    with pytest.raises(FatalProviderError):
        _provider("codex-cli", Fake(Completed(1, json.dumps(ev), ""))).complete(_req())


def test_codex_reads_last_message_file_and_usage_events() -> None:
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "stdout copy"}},
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7},
        },
    ]
    stdout = "\n".join(json.dumps(e) for e in events)
    fake = Fake(Completed(0, stdout, ""), write={ANSWER_FILE: "[1] Chào"})
    res = _provider("codex-cli", fake).complete(_req())
    argv, stdin, _cwd, _env = fake.calls[0]
    assert argv[:2] == ["codex", "exec"] and argv[-1] == "-"
    assert "-m" not in argv  # "default" leaves the plan's model choice to codex
    assert argv[argv.index("--sandbox") + 1] == "read-only" and "--ignore-user-config" in argv
    assert stdin.startswith("# Hướng dẫn\nSYS rules")
    assert res.text == "[1] Chào"
    assert res.usage.cache_hit_tokens == 60 and res.usage.cache_miss_tokens == 40


def test_codex_turn_failed_with_usage_limit() -> None:
    ev = {
        "type": "turn.failed",
        "error": {"message": "You've hit your usage limit. Try again at 9:16 AM"},
    }
    with pytest.raises(QuotaExhaustedError):
        _provider("codex-cli", Fake(Completed(1, json.dumps(ev), ""))).complete(_req())


def test_codex_empty_answer_is_transient() -> None:
    with pytest.raises(TransientError):
        _provider("codex-cli", Fake(Completed(0, "", ""))).complete(_req())


def test_quota_is_not_retried_by_the_runner() -> None:
    ev = {"type": "turn.failed", "error": {"message": "usage limit reached"}}
    fake = Fake(Completed(1, json.dumps(ev), ""))
    slept: list[float] = []
    runner = LLMRunner(_provider("codex-cli", fake), retry=RetryPolicy(sleep=slept.append))
    with pytest.raises(QuotaExhaustedError):
        runner.complete(_req(), purpose="translate.scene")
    assert len(fake.calls) == 1 and slept == []


def test_factory_builds_cli_profiles() -> None:
    assert isinstance(make_provider("codex-cli"), CLIProvider)


def test_codex_lists_the_models_its_catalog_shows() -> None:
    # `codex debug models` is local and free; hidden entries (reserve, review) are not choices.
    catalog = {
        "models": [
            {"slug": "gpt-a", "visibility": "list"},
            {"slug": "gpt-hidden", "visibility": "hide"},
            {"slug": "gpt-b", "visibility": "list"},
        ]
    }
    fake = Fake(Completed(0, json.dumps(catalog), ""))
    assert _provider("codex-cli", fake).list_models() == ["gpt-a", "gpt-b"]
    assert fake.calls[0][0][-2:] == ["debug", "models"]


def test_codex_model_list_failure_is_a_provider_error() -> None:
    with pytest.raises(ProviderError, match="boom"):
        _provider("codex-cli", Fake(Completed(1, "", "boom"))).list_models()
    with pytest.raises(ProviderError):
        _provider("codex-cli", Fake(Completed(0, "not json", ""))).list_models()
