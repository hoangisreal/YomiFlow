"""Subscription providers: the vendor's own, unmodified CLI run as a subprocess.

Codex (ChatGPT plan) and Claude Code (Claude plan, off until the user turns it on); ``agy`` runs
over ACP (``llm/acp.py``), see ADR-0009. The rules that keep this within the vendors' terms:

* YomiFlow never reads, copies or forwards their credentials, and never points them at another
  endpoint: ``*_API_KEY`` and ``*_BASE_URL`` variables are removed from the child environment
  (a stray key would also silently switch billing from the plan to the API).
* Each profile caps its own parallel runs, and an exhausted plan quota stops the whole run
  (:class:`QuotaExhaustedError`) instead of hammering the service with retries.

A chat request (system + earlier turns + the current ask) is flattened into one task text,
because the CLI takes a single prompt per run. ``flatten``, ``child_env``, ``resolve_argv``
and ``classify`` are shared with the ACP provider.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from yomiflow.infra.llm.catalog import entry_for
from yomiflow.infra.llm.claude_code import (
    ToolError,
    claude_argv,
    claude_env,
    find_tool,
    read_claude,
)
from yomiflow.infra.llm.errors import (
    AccountError,
    ConnectionLostError,
    FatalProviderError,
    LLMError,
    ProviderError,
    RefusalError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.infra.llm.vendor_text import mask
from yomiflow.shared.errors import coded

if TYPE_CHECKING:
    from yomiflow.infra.llm.codex_server import CodexSessions

logger = logging.getLogger(__name__)

ANSWER_FILE = "answer.md"
# Listing models reads a local catalog: it answers in a second or two.
MODEL_LIST_TIMEOUT_S = 30.0
# Anything that would bill an API key instead of the plan, or route the CLI elsewhere.
_STRIP_ENV = re.compile(r".*(_API_KEY|_BASE_URL|_AUTH_TOKEN)$")
_QUOTA = re.compile(
    r"usage limit|hit your|weekly limit|limit reached|quota|rate.?limit|too many requests|\b429\b"
    r"|resets? (at|in|on)|try again (at|in)|out of (credits|usage)|credit balance",
    re.IGNORECASE,
)
_AUTH = re.compile(
    r"not logged in|log ?in|sign(ed)? ?(in|out)|authenticat|unauthori[sz]ed|\b401\b|\b403\b",
    re.IGNORECASE,
)
# Codex's own settings that keep what a book never needs out of every request: with its tools,
# skills and folder context a one-line question took 11.6k input tokens, without them 6.0k
# (0.179, 2026-12-24). Its system prompt stays (ADR-0009). No quotes: a .cmd shim refuses them.
CODEX_LEAN = (
    "project_doc_max_bytes=0",
    "notify=[]",  # the user's own "turn finished" program: not once per scene
    "include_environment_context=false",  # holds the temp folder's name: new for every call
    "include_permissions_instructions=false",
    "include_apps_instructions=false",
    "skills.include_instructions=false",
    "web_search=disabled",
    "agents.enabled=false",
    *(
        f"features.{name}=false"
        for name in (
            "apps",
            "plugins",
            "multi_agent",
            "multi_agent_v2",
            "image_generation",
            "browser_use",
            "browser_use_external",
            "in_app_browser",
            "computer_use",
            "shell_tool",
            "unified_exec",
            "goals",
            "hooks",
            "tool_suggest",
            "sleep_tool",
            "view_image",
            "memories",
            "remote_plugin",
            "workspace_dependencies",
            "skill_mcp_dependency_install",
        )
    ),
)
_UNKNOWN = re.compile(r"unknown (?:configuration field|feature flag:?) `?([\w.-]+)`?", re.I)


def without_unknown(switches: Sequence[str], stderr: str) -> list[str] | None:
    """``switches`` without the one this Codex version says it does not know (features come and
    go between versions, and one unknown name refuses the whole start); None: not the reason."""
    found = _UNKNOWN.search(stderr)
    if found is None:
        return None
    left = [s for s in switches if s.split("=", 1)[0] != found[1]]
    if len(left) == len(switches):
        return None
    logger.info("codex không biết khóa cấu hình %s; bỏ qua khóa này", found[1])
    return left


# Plan quotas reset after hours; waiting inside a run would look like a stuck job.
QUOTA_HINT = "hết hạn mức của gói subscription; chạy lại sau khi hạn mức được làm mới"


class QuotaExhaustedError(AccountError):
    """The plan's usage window is used up: stop the run, never retry in a loop."""


@dataclass(frozen=True, slots=True)
class Completed:
    returncode: int
    stdout: str
    stderr: str


# (argv, stdin text, working dir, env, timeout seconds) -> Completed; injected in tests.
Runner = Callable[[list[str], str, Path, dict[str, str], float], Completed]


# cmd.exe re-parses a .cmd/.bat command line: `"` breaks out of quoting, `%`/`!` expand
# variables even inside quotes, newlines end the command; `&|<>^()` act when unquoted.
_CMD_ALWAYS_UNSAFE = re.compile(r'["%!\r\n]')
_CMD_UNQUOTED_UNSAFE = re.compile(r"[&|<>^()]")


def resolve_argv(
    argv: list[str],
    path: str | None,
    *,
    windows: bool = sys.platform == "win32",
    which: Callable[..., str | None] = shutil.which,
) -> list[str]:
    """Resolve the binary like a shell would and refuse argv that a .cmd shim would mangle.

    Windows CreateProcess does not try PATHEXT, so `agy` installed by npm (`agy.cmd`) is "not
    found" unless resolved here. Prompts never go on argv (stdin/files only); this guards the
    fixed flags and model names that do (BatBadBut, CVE-2024-24576 class).
    """
    exe = which(argv[0], path=path) or argv[0]
    if windows and Path(exe).suffix.lower() in {".cmd", ".bat"}:
        for arg in argv[1:]:
            quoted = any(c.isspace() for c in arg)  # subprocess quotes only these
            if _CMD_ALWAYS_UNSAFE.search(arg) or (not quoted and _CMD_UNQUOTED_UNSAFE.search(arg)):
                raise coded(
                    FatalProviderError(
                        f"{Path(exe).name} là file .cmd: tham số {arg!r} không an toàn qua "
                        "cmd.exe; đặt `binary` trỏ tới file .exe/.js gốc trong [providers.<tên>]"
                    ),
                    "cli_unsafe_cmd",
                    file=Path(exe).name,
                    arg=arg,
                )
    return [exe, *argv[1:]]


def run_subprocess(
    argv: list[str], stdin: str, cwd: Path, env: dict[str, str], timeout: float
) -> Completed:
    argv = resolve_argv(argv, env.get("PATH"))
    # Its own process group: npm's `codex` is a node shim that starts the real binary, and
    # killing only the shim on a timeout left that binary running and spending plan quota.
    group: dict[str, Any] = (
        {"start_new_session": True}
        if os.name == "posix"
        else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    )
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=cwd,
            env=env,
            text=True,
            encoding="utf-8",
            **group,
        )
    except FileNotFoundError:
        raise coded(
            FatalProviderError(
                f"không tìm thấy lệnh {argv[0]!r}; cài CLI chính chủ hoặc đặt `binary` trong "
                "[providers.<tên>] của config.toml"
            ),
            "cli_not_found",
            cmd=argv[0],
        ) from None
    try:
        out, err = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _end(proc)
        raise coded(
            TransientError(f"{argv[0]}: quá {timeout:.0f}s không trả lời"),
            "llm_timeout",
            name=argv[0],
            seconds=round(timeout),
        ) from None
    except BaseException:
        # Ctrl-C or a stopping job: in its own session the child never sees the terminal's
        # SIGINT, so it would keep running (and spending quota) unless we end it here.
        _end(proc)
        raise
    return Completed(proc.returncode, out, err)


def _end(proc: subprocess.Popen[str]) -> None:
    kill_tree(proc)
    # Reap; bounded, since on Windows a survivor holding the pipe would block for good.
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.communicate(timeout=5)


def kill_tree(proc: subprocess.Popen[str]) -> None:
    """SIGKILL the child's process group (POSIX) or its tree via taskkill (Windows)."""
    if os.name == "posix":
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        return
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
            timeout=10,
        )
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


_WINDOWS = os.name == "nt"
# A Windows child without SystemRoot cannot load Winsock (WinError 10106), so a Python agent
# dies importing asyncio; these are system paths, never credentials.
_WINDOWS_KEEP = frozenset({"SYSTEMROOT", "WINDIR"})


def child_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    if _WINDOWS:
        present = {k.upper() for k in env}
        env |= {k: v for k, v in os.environ.items() if k.upper() in _WINDOWS_KEEP - present}
    return {k: v for k, v in env.items() if not _STRIP_ENV.match(k)}


def flatten(messages: tuple[Message, ...], *, json_mode: bool) -> tuple[str, str]:
    """(system text, task text) from a chat request; the last user turn is the current ask."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns = [m for m in messages if m.role != "system"]
    if not turns or turns[-1].role != "user":
        raise coded(
            ProviderError("CLI provider: yêu cầu phải kết thúc bằng lượt của người dùng"),
            "cli_bad_request",
        )
    *history, current = turns
    parts: list[str] = []
    if history:
        parts.append("# Hội thoại trước đó (để hiểu ngữ cảnh; KHÔNG trả lời lại các lượt này)")
        for m in history:
            who = "Người dùng" if m.role == "user" else "Bạn đã trả lời"
            parts.append(f"## {who}\n{m.content}")
    parts.append("# Yêu cầu hiện tại\n" + current.content)
    parts.append(answer_rule(json_mode=json_mode))
    return system, "\n\n".join(parts)


def answer_rule(*, json_mode: bool) -> str:
    """What ends every ask: an agent likes to add a sentence about what it did."""
    rule = "Chỉ trả lời yêu cầu hiện tại, đúng định dạng đã quy định; không thêm lời dẫn."
    return rule + " Chỉ trả về một đối tượng JSON hợp lệ." if json_mode else rule


def classify(who: str, message: str) -> ProviderError:
    text = message.strip()[:300]
    if _QUOTA.search(text):
        return QuotaExhaustedError(f"{who}: {QUOTA_HINT} ({text})")
    if _AUTH.search(text):
        return AccountError(
            f"{who}: chưa đăng nhập hoặc phiên đã hết hạn; mở `{who}` một lần để đăng nhập ({text})"
        )
    return ProviderError(f"{who}: {text or 'lỗi không rõ'}")


_HTTP_STATUS = re.compile(r"\b(?:HTTP|API Error:?) (\d{3})\b")
_NO_NETWORK = re.compile(
    r"unable to connect|connection (error|refused|reset)|ECONN\w+|ENOTFOUND|EAI_AGAIN|fetch failed",
    re.IGNORECASE,
)
_TOO_LONG = re.compile(r"exceeded the \S+ output token", re.IGNORECASE)
_USAGE_POLICY = re.compile(r"usage policy", re.IGNORECASE)


def _claude_error(message: str, usage: Usage) -> LLMError:
    """Claude Code's own words, sorted by the HTTP status in them first: its advice for an
    overloaded server ("try again in a moment") reads like that of a used-up plan."""
    who = "claude"
    text = message.strip()[:300]
    found = _HTTP_STATUS.search(text)
    status = int(found[1]) if found else 0
    if status >= 500 or status in {408, 409} or (not status and "timed out" in text.lower()):
        return TransientError(f"{who}: máy chủ của Anthropic đang lỗi hoặc quá tải ({text})")
    if status == 404:
        return FatalProviderError(f"{who}: không có model này hoặc gói không dùng được ({text})")
    if _USAGE_POLICY.search(text):
        return RefusalError(f"{who}: Claude từ chối yêu cầu này ({text})", usage)
    if _TOO_LONG.search(text):
        return TruncatedError(f"{who}: câu trả lời chạm giới hạn độ dài ({text})", usage)
    if not status and _NO_NETWORK.search(text):
        return ConnectionLostError(f"{who}: không nối được tới máy chủ ({text})")
    return classify(who, text)


class CLIProvider:
    """One vendor CLI behind the provider interface (``complete`` is thread-safe)."""

    subscription = True
    # One gate per profile name across every provider instance: the quota is per account.
    _gates: ClassVar[dict[str, threading.BoundedSemaphore]] = {}
    _gates_lock: ClassVar[threading.Lock] = threading.Lock()

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        runner: Runner = run_subprocess,
        env: Mapping[str, str] | None = None,
    ) -> None:
        if profile.cli is None:
            raise coded(
                ProviderError(f"provider {profile.name}: thiếu `cli` (codex)"),
                "cli_missing_tool",
                name=profile.name,
            )
        self.profile = profile
        self.name = profile.name
        self.tool = profile.cli
        wanted = profile.binary or self.tool
        self.binary = (find_tool(wanted) if runner is run_subprocess else None) or wanted
        self.prices = profile.prices
        self._run = runner
        self._env = child_env(env)
        self._switches = [*CODEX_LEAN]
        # One live Codex for all requests (started by the first one); None: ``codex exec``.
        self._sessions: CodexSessions | None = None
        self._live = runner is run_subprocess and self.tool == "codex"
        # One folder for all requests: Claude Code writes its path into the prompt, and a
        # new one each time would keep Anthropic's cache from finding what follows it.
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        self._live_lock = threading.Lock()
        with CLIProvider._gates_lock:
            gate = CLIProvider._gates.get(profile.name)
            if gate is None:
                gate = threading.BoundedSemaphore(profile.parallel_limit() or 1)
                CLIProvider._gates[profile.name] = gate
        self._gate = gate

    def list_models(self) -> list[str]:
        """The models codex offers this account (``codex debug models``: local, no quota);
        entries it hides itself (reserve, review) are not choices. Claude Code
        has no such command: the ids Anthropic documents."""
        if self.tool == "claude":
            entry = entry_for("claude-cli")
            return list(entry.models) if entry else []
        with tempfile.TemporaryDirectory(prefix=f"yomiflow-{self.tool}-") as tmp:
            done = self._run(
                [self.binary, "debug", "models"], "", Path(tmp), self._env, MODEL_LIST_TIMEOUT_S
            )
        if done.returncode != 0:
            raise classify(self.tool, done.stderr or done.stdout)
        try:
            data = json.loads(done.stdout)
        except json.JSONDecodeError:
            raise ProviderError(f"{self.tool}: danh sách model không đọc được") from None
        entries = data.get("models", []) if isinstance(data, dict) else data
        return [
            str(m["slug"])
            for m in entries
            if isinstance(m, dict) and m.get("slug") and m.get("visibility", "list") == "list"
        ]

    def complete(self, request: LLMRequest) -> LLMResult:
        system, task = flatten(request.messages, json_mode=request.json_mode)
        with self._gate:
            started = time.monotonic()  # time in the queue is not the model's latency
            if self.tool == "codex":
                text, usage = self._ask_codex(request, system, task)
            else:
                text, usage = self._claude(request, system, task)
        if not text.strip():
            raise coded(
                TransientError(f"{self.tool}: trả lời rỗng"), "llm_empty_reply", name=self.tool
            )
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=text,
            usage=usage,
            finish_reason="stop",
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def _ask_codex(self, request: LLMRequest, system: str, task: str) -> tuple[str, Usage]:
        live = self._ask_live(request)
        if live is not None:
            return live
        with tempfile.TemporaryDirectory(prefix=f"yomiflow-{self.tool}-") as tmp:
            return self._codex(Path(tmp), request, system, task)

    def _ask_live(self, request: LLMRequest) -> tuple[str, Usage] | None:
        """Answer over the live Codex; None when this version cannot be used that way."""
        if not self._live:
            return None
        from yomiflow.infra.llm.codex_server import CodexServerUnavailable, CodexSessions

        with self._live_lock:
            if self._sessions is None:
                base = [self.binary, *self.profile.args]
                self._sessions = CodexSessions(base, self._switches, self._env)
            sessions = self._sessions
        try:
            return sessions.complete(request, self.profile.request_timeout())
        except CodexServerUnavailable as exc:
            logger.warning(
                "codex app-server không dùng được (%s): chuyển sang codex exec, tốn thêm token",
                mask(str(exc)),
            )
            self._live = False
            return None

    def _work(self) -> Path:
        with self._live_lock:
            if self._folder is None:
                self._folder = tempfile.TemporaryDirectory(
                    prefix=f"yomiflow-{self.tool}-", ignore_cleanup_errors=True
                )
            return Path(self._folder.name)

    def _claude(self, request: LLMRequest, system: str, task: str) -> tuple[str, Usage]:
        """One question to Claude Code, in a process of its own."""
        work = self._work()
        system_file = None
        if system:
            # Named by its content: requests running side by side may differ.
            digest = hashlib.sha256(system.encode()).hexdigest()[:16]
            system_file = work / f"{digest}.md"
            with self._live_lock:  # or another request could read it half-written
                if not system_file.exists():
                    system_file.write_text(system, encoding="utf-8", newline="\n")
        effort = "low" if request.thinking == "off" else request.thinking
        argv = [
            self.binary,
            *self.profile.args,
            *claude_argv(effort, str(system_file) if system_file else None),
            *self._model_args("--model", request.model),
        ]
        done = self._run(argv, task, work, claude_env(self._env), self.profile.request_timeout())
        try:
            return read_claude(done.stdout)
        except ToolError as exc:
            raise _claude_error(str(exc).strip() or done.stderr, exc.usage) from None

    def _exec(self, argv: list[str], stdin: str, work: Path) -> Completed:
        return self._run(argv, stdin, work, self._env, self.profile.request_timeout())

    def _model_args(self, flag: str, model: str) -> list[str]:
        return [] if model in {"", "default"} else [flag, model]

    # ------------------------------------------------------------------ codex
    def _codex(self, work: Path, request: LLMRequest, system: str, task: str) -> tuple[str, Usage]:
        answer = work / ANSWER_FILE
        prompt = f"# Hướng dẫn\n{system}\n\n{task}" if system else task
        # Unset, Codex thinks at the model's default (medium): "off" is its lowest level.
        effort = "low" if request.thinking == "off" else request.thinking
        while True:
            argv = [
                self.binary,
                *self.profile.args,
                "exec",
                "--json",
                "--ephemeral",
                "--skip-git-repo-check",
                "--ignore-user-config",
                "--sandbox",
                "read-only",
                *(a for s in self._switches for a in ("-c", s)),
                "-c",
                f"model_reasoning_effort={effort}",
                *self._model_args("-m", request.model),
                "-o",
                str(answer),
                "-",
            ]
            done = self._exec(argv, prompt, work)
            left = without_unknown(self._switches, done.stderr) if done.returncode else None
            if left is None:
                break
            self._switches = left  # refused before anything was sent: ask again without it
        text, usage, error = "", Usage(), ""
        for line in done.stdout.splitlines():
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = ev.get("type")
            item = ev.get("item") or {}
            if kind == "item.completed" and item.get("type") in {
                "agent_message",
                "assistant_message",
            }:
                text = str(item.get("text") or "")
            elif kind == "turn.completed":
                u = ev.get("usage") or {}
                hit = int(u.get("cached_input_tokens") or 0)
                total = int(u.get("input_tokens") or 0)
                usage = Usage(
                    input_tokens=total,
                    cache_hit_tokens=hit,
                    cache_miss_tokens=max(0, total - hit),
                    output_tokens=int(u.get("output_tokens") or 0),
                    reasoning_tokens=int(u.get("reasoning_output_tokens") or 0),
                )
            elif kind == "turn.failed":
                error = str((ev.get("error") or {}).get("message") or "turn failed")
            elif kind == "error" and not str(ev.get("message", "")).startswith("Reconnecting"):
                error = str(ev.get("message") or "error")
        if answer.exists():
            text = answer.read_text(encoding="utf-8") or text
        if error or (done.returncode != 0 and not text):
            raise classify("codex", error or done.stderr)
        return text, usage


def cli_available(profile: ProviderProfile) -> bool:
    return find_tool(profile.binary or profile.cli or "") is not None
