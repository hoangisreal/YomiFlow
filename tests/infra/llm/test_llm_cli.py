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
from yomiflow.infra.llm.claude_code import find_tool
from yomiflow.infra.llm.cli import (
    ANSWER_FILE,
    CLIProvider,
    Completed,
    QuotaExhaustedError,
    child_env,
    flatten,
    run_subprocess,
)
from yomiflow.infra.llm.errors import (
    AccountError,
    ConnectionLostError,
    FatalProviderError,
    NotEnabledError,
    ProviderError,
    RefusalError,
    TransientError,
    TruncatedError,
)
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
    if not Path("/proc/self/stat").exists():  # macOS
        return True
    # A killed child of a dead parent can linger as a zombie until init reaps it, maybe just now.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        return stat.split(") ", 1)[1][0] not in "ZX"  # X: being reaped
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


def test_the_agy_command_line_stays_gone_and_claude_is_off() -> None:
    # agy runs over ACP; Claude Code needs the user's yes to its warning first (ADR-0009).
    assert "agy-cli" not in PRESETS and PRESETS["agy"].kind == "acp"
    assert PRESETS["claude-cli"].enabled is False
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


# ------------------------------------------------------------------ Claude Code
_CLAUDE = PRESETS["claude-cli"].model_copy(update={"enabled": True})


def _claude_says(**fields: Any) -> str:
    # The shape Claude Code 2.1.358 answers with (a real call, 2026-12-24).
    result = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "api_error_status": None,
        "stop_reason": "end_turn",
        "result": "[1] Quán trọ yên ắng.",
        "usage": {
            "input_tokens": 2,
            "cache_creation_input_tokens": 100,
            "cache_read_input_tokens": 5230,
            "output_tokens": 55,
            "output_tokens_details": {"thinking_tokens": 7},
        },
    }
    return json.dumps({**result, **fields})


def _ask(**kw: Any) -> LLMRequest:
    talk = (Message(role="system", content="Sổ tay."), Message(role="user", content="[1] Quiet."))
    return LLMRequest(model="claude-haiku-5-5", messages=talk, **kw)


def test_claude_code_is_asked_without_tools_and_its_usage_counts_the_cache() -> None:
    seen: list[tuple[list[str], str, Path, dict[str, str], str]] = []

    def run(argv: list[str], stdin: str, cwd: Path, env: dict[str, str], _t: float) -> Completed:
        system = Path(argv[argv.index("--append-system-prompt-file") + 1])
        seen.append((argv, stdin, cwd, env, system.read_text(encoding="utf-8")))
        return Completed(0, _claude_says(), "")

    env = {"PATH": "x", "ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_USE_BEDROCK": "1"}
    provider = CLIProvider(_CLAUDE, runner=run, env=env)
    out = provider.complete(_ask())
    provider.complete(_ask(thinking="high"))
    argv, stdin, cwd, child, system = seen[0]
    assert argv[:2] == ["claude", "-p"] and argv[argv.index("--tools") + 1] == ""
    assert {"--strict-mcp-config", "--safe-mode", "--no-session-persistence"} <= set(argv)
    assert argv[argv.index("--setting-sources") + 1] == ""  # its env could redirect the book
    assert argv[argv.index("--effort") + 1] == "low" and "high" in seen[1][0]
    assert argv[-2:] == ["--model", "claude-haiku-5-5"]
    assert system == "Sổ tay." and "[1] Quiet." in stdin and "Quiet" not in " ".join(argv)
    assert seen[1][2] == cwd  # a new folder each time would miss the cache
    assert not {"ANTHROPIC_API_KEY", "CLAUDE_CODE_USE_BEDROCK"} & set(child)
    assert out.text == "[1] Quán trọ yên ắng." and out.finish_reason == "stop"
    usage = out.usage
    assert (usage.input_tokens, usage.cache_hit_tokens, usage.cache_miss_tokens) == (
        5332,
        5230,
        102,
    )
    assert (usage.output_tokens, usage.reasoning_tokens) == (55, 7)


@pytest.mark.parametrize(
    ("stdout", "error"),
    [
        (_claude_says(is_error=True, result="Not logged in · Please run /login"), AccountError),
        (
            _claude_says(is_error=True, result="You've hit your limit · resets 3pm"),
            QuotaExhaustedError,
        ),
        (_claude_says(is_error=True, result="", api_error_status=429), QuotaExhaustedError),
        # Claude Code's words for an overloaded server, a missing model and no network.
        (
            _claude_says(
                is_error=True,
                api_error_status=529,
                result="API Error: Overloaded. This is usually temporary — try again in a moment.",
            ),
            TransientError,
        ),
        (
            _claude_says(is_error=True, result="API Error: 500 Internal server error"),
            TransientError,
        ),
        (
            _claude_says(is_error=True, api_error_status=404, result="issue with the model"),
            FatalProviderError,
        ),
        (
            _claude_says(is_error=True, result="API Error: Unable to connect (ECONNREFUSED)"),
            ConnectionLostError,
        ),
        (
            _claude_says(is_error=True, result="appears to violate our Usage Policy"),
            RefusalError,
        ),
        (
            _claude_says(is_error=True, result="exceeded the 32000 output token maximum"),
            TruncatedError,
        ),
        (_claude_says(stop_reason="max_tokens"), TruncatedError),
        (
            _claude_says(is_error=True, stop_reason="refusal", result="can't help with this"),
            RefusalError,
        ),
        (_claude_says(is_error=True, result="Request timed out"), TransientError),
        ("Segmentation fault", ProviderError),
        ("", ProviderError),
        (_claude_says(result=""), TransientError),
    ],
)
def test_what_claude_code_refuses_is_an_error_not_a_translation(
    stdout: str, error: type[Exception]
) -> None:
    provider = CLIProvider(_CLAUDE, runner=lambda *_a: Completed(1, stdout, "boom"), env={})
    with pytest.raises(error):
        provider.complete(_ask())


def test_claude_code_runs_only_after_the_user_turned_it_on() -> None:
    with pytest.raises(NotEnabledError):
        make_provider("claude-cli", PRESETS)


def test_a_program_beside_the_path_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    assert find_tool("claude") is None
    file = tmp_path / ".local" / "bin" / ("claude.exe" if sys.platform == "win32" else "claude")
    file.parent.mkdir(parents=True)
    file.write_bytes(b"")
    assert find_tool("claude") == str(file)
    assert find_tool(str(tmp_path / "elsewhere" / "claude")) is None
