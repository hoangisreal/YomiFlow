"""Subscription agents over ACP (Agent Client Protocol): agy today, other ACP agents later.

The genuine agent binary (``agy acp``) is started by the first request, kept for the next ones
and spoken to over stdio with ``agent-client-protocol``. ADR-0009 sets the rules:

* (a) the whole task (instructions + scene) goes in the prompt and the translation is read from
  the agent's message; no job/answer files, so the agent has no reason to touch the disk.
  Our text is a user prompt: the agent keeps its own system prompt and tools.
* (b) every tool call is watched. A location outside the private job folder, or a tool whose
  reach cannot be checked (``execute``, ``delete``, ``move``, ``fetch``), cancels the session
  and stops the run with :class:`SandboxViolationError`. agy reports tool calls once they are
  already running, so (b) detects rather than prevents; (a) is the real barrier.
* The client advertises no file system and no terminal; permission requests are granted only
  for paths inside the job folder.
* Same env scrubbing, per-account parallel cap and quota handling as ``llm/cli.py``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import logging
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import acp
from acp.schema import (
    AllowedOutcome,
    ClientCapabilities,
    DeniedOutcome,
    FileSystemCapabilities,
    ImageContentBlock,
    Implementation,
    PermissionOption,
    RequestPermissionResponse,
    TextContentBlock,
    ToolCallUpdate,
)

from yomiflow import __version__
from yomiflow.infra.llm.cli import answer_rule, child_env, classify, flatten, resolve_argv
from yomiflow.infra.llm.effort import LEVEL_SUFFIX
from yomiflow.infra.llm.errors import (
    AccountError,
    FatalProviderError,
    NoModelCallError,
    RefusalError,
    SandboxViolationError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.live import held
from yomiflow.infra.llm.profiles import ProviderProfile, nearest_effort
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

# Rule (a): the answer comes back as a message; no files, no commands.
ANSWER_RULE = (
    "Trả lời trực tiếp trong tin nhắn này: không đọc, ghi file hay chạy lệnh; "
    "mọi dữ liệu cần thiết đã có ở trên."
)
MAX_SESSIONS = 8  # conversations kept per agent process: a chapter, its repairs, a review
# Allow-list of ACP tool kinds; anything else (execute, delete, move, fetch, other, switch_mode,
# or a kind the library could not parse, which arrives as None) cannot be bounded by a path
# check and stops the run.
ALLOWED_KINDS = frozenset({"read", "edit", "search", "think"})
# Permission requests are granted only for these, and only inside the job folder.
GRANTABLE_KINDS = frozenset({"read", "edit"})
# raw_input keys that may name a location (agy: Path, AbsolutePath, TargetFile; also plurals,
# SearchPaths, Uri, Url, Cwd, Glob...). Matched anywhere in the key, at any nesting depth.
_PATH_KEY = re.compile(r"path|file|dir|uri|url|cwd|target|dest|source|glob", re.I)
_URI = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
_WIN_DRIVE = re.compile(r"^[a-z]:[\\/]", re.I)
# "gemini-4-neon-medium" = model "gemini-4-neon" + thought_level "medium".
# An answer to one of our prompts, whatever words it contains: a numbered line, a doubt
# (`? [n] reason`), JSON, or the editor's bare "OK" (nothing to change).
_ANSWER = re.compile(r"^\W*\[\d+\]|^\s*(?:[{\[]|```)|\A\W*OK\W*\Z", re.M | re.I)
# agy ends a turn that Google's filter stopped like any other and says so in the answer, alone or
# below the lines already written. Only its own mark may come first: a story can quote the words.
_BLOCKED = re.compile(
    r"^[\s⚠\ufe0f]*agent executor error:.*\bblocked by content safety filters\b", re.M | re.I
)
CANCEL_WAIT_S = 2.0
# Listing models starts the agent and opens a session, without a prompt.
MODEL_LIST_TIMEOUT_S = 60.0
REAP_WAIT_S = 2.0
EXIT_POLL_S = 0.1
ANSWER_POLL_S = 0.5
STDERR_TAIL = 4096


class _Tail:
    """The last few KiB of the agent's stderr, kept to classify a crash (quota, sign-in)."""

    def __init__(self) -> None:
        self._buf = bytearray()

    async def drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(4096):
            self._buf += chunk
            del self._buf[:-STDERR_TAIL]

    def clear(self) -> None:
        self._buf.clear()

    @property
    def text(self) -> str:
        return self._buf.decode("utf-8", errors="replace")


def _crash_cause(who: str, stderr: str) -> FatalProviderError | None:
    """A quota or sign-in error named on any stderr line, last lines first.

    ``classify`` reads only the first 300 chars, and the telling line usually comes last.
    """
    for line in reversed(stderr.splitlines()):
        if line.strip():
            cause = classify(who, line)
            if isinstance(cause, FatalProviderError):
                return cause
    return None


async def _exited(proc: asyncio.subprocess.Process) -> int:
    """The exit code as soon as the agent itself exits.

    Not ``proc.wait()``: before gh-119710 (e.g. CPython 3.14.4, Ubuntu 26.04's python3.14) it
    also waits for every pipe to close, and a child the agent started can hold stdout open long
    after the agent died. ``returncode`` is set by the child watcher at exit on every version.
    """
    while proc.returncode is None:
        await asyncio.sleep(EXIT_POLL_S)
    return proc.returncode


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    """SIGKILL the agent's process group (POSIX) or its tree via taskkill (Windows)."""
    if os.name == "posix":
        # The group outlives its leader: children may still run after agy itself exited.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        return
    if proc.returncode is not None:
        return  # Windows has no group id to reach orphans; a reaped pid may be reused
    with contextlib.suppress(OSError):
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
            timeout=REAP_WAIT_S * 2,
        )
    with contextlib.suppress(ProcessLookupError):
        proc.kill()


def raw_paths(raw_input: Any, *, under_path_key: bool = False) -> list[str]:
    """String values under path-like keys anywhere in a tool call's ``raw_input``."""
    if isinstance(raw_input, str):
        return [raw_input] if under_path_key and raw_input.strip() else []
    if isinstance(raw_input, dict):
        found: list[str] = []
        for key, value in raw_input.items():
            hit = under_path_key or bool(_PATH_KEY.search(str(key)))
            found += raw_paths(value, under_path_key=hit)
        return found
    if isinstance(raw_input, list):
        return [p for item in raw_input for p in raw_paths(item, under_path_key=under_path_key)]
    return []


def _inside(root: Path, raw: str) -> bool:
    """Fail closed: only a plain or ``file://`` path that resolves under ``root`` is inside."""
    text = raw.strip()
    if text.lower().startswith("file:"):
        # Only the plain local form file:///abs; file://host/..., file:/abs and friends are
        # read differently by different tools.
        if not text.lower().startswith("file:///"):
            return False
        text = text[len("file://") :]
        if os.name == "nt" and _WIN_DRIVE.match(text[1:]):
            text = text[1:]  # file:///C:/x names C:/x; "/C:/x" is no absolute Windows path
    elif _URI.match(text):
        return False  # https://, smb://...: not a local path we can bound
    # $VAR / %VAR% are expanded, %2F decoded by whoever runs the tool, not by us.
    if text.startswith("$") or "${" in text or "%" in text:
        return False
    if os.name != "nt" and _WIN_DRIVE.match(text):
        return False
    path = Path(os.path.expanduser(text))
    try:
        return (path if path.is_absolute() else root / path).resolve().is_relative_to(root)
    except OSError, ValueError:
        return False


def outside_paths(work: Path, locations: list[str], raw_input: Any) -> list[str]:
    """Paths among ``locations`` and path-like ``raw_input`` values that leave ``work``."""
    root = work.resolve()
    return [raw for raw in [*locations, *raw_paths(raw_input)] if not _inside(root, raw)]


def _call_paths(call: Any) -> list[str]:
    """``locations`` plus the targets of diff content (an edit may report only those)."""
    paths = [loc.path for loc in getattr(call, "locations", None) or []]
    for item in getattr(call, "content", None) or []:
        if getattr(item, "type", None) == "diff" and getattr(item, "path", None):
            paths.append(item.path)
    return paths


class _Client:
    """Our side of ACP: collects the answer and judges every tool call."""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.violation = ""
        self.images = False
        self.greeted = False  # initialize comes once per process
        self.violated = asyncio.Event()
        self._parts: list[str] = []
        self._message_id: str | None = None
        self._fresh = True
        self._session: str | None = None  # the conversation whose answer is being collected
        # tool_call_update may omit fields that did not change, kind included.
        self._kinds: dict[tuple[str, str], str | None] = {}

    def begin(self, session_id: str) -> None:
        """Collect a new answer: the process stays, the last answer is forgotten."""
        self._session = session_id
        self._parts, self._message_id, self._fresh = [], None, True
        self._kinds.clear()  # what a tool was allowed to be in an earlier turn proves nothing

    def end(self) -> None:
        """The answer is complete: whatever is still said belongs to no request."""
        self._session = None

    @property
    def text(self) -> str:
        return "".join(self._parts)

    def _kind(self, session_id: str, call: Any) -> str | None:
        call_id = (session_id, str(getattr(call, "tool_call_id", "")))
        # A call that starts says its own kind: ids come back in later turns of the process.
        starts = getattr(call, "session_update", "") == "tool_call"
        known = None if starts else self._kinds.get(call_id)
        kind = getattr(call, "kind", None) or known
        self._kinds[call_id] = kind
        return kind

    def _flag(self, title: str, bad: list[str]) -> None:
        if not self.violation:
            self.violation = f"{title}: {', '.join(bad)}"
            self.violated.set()

    def _watch(self, session_id: str, call: Any) -> tuple[str | None, list[str], list[str]]:
        """(kind, every path named, offending items); flags a violation if any."""
        kind = self._kind(session_id, call)
        raw_input = getattr(call, "raw_input", None)
        paths = [*_call_paths(call), *raw_paths(raw_input)]
        bad = [f"tool {kind or 'không rõ loại'}"] if kind not in ALLOWED_KINDS else []
        bad += outside_paths(self.work, _call_paths(call), raw_input)
        if bad:
            self._flag(str(getattr(call, "title", None) or "tool call"), bad)
        return kind, paths, bad

    async def request_permission(
        self,
        session_id: str,
        tool_call: ToolCallUpdate,
        options: list[PermissionOption],
        **kwargs: Any,
    ) -> RequestPermissionResponse:
        kind, paths, bad = self._watch(session_id, tool_call)
        # Only grant what we could check: file tools naming at least one path, all inside.
        allow = next((o for o in options if o.kind == "allow_once"), None)
        if not bad and kind in GRANTABLE_KINDS and paths and allow is not None:
            return RequestPermissionResponse(outcome=AllowedOutcome(option_id=allow.option_id))
        return RequestPermissionResponse(outcome=DeniedOutcome(outcome="cancelled"))

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        kind = getattr(update, "session_update", "")
        if kind == "agent_message_chunk":
            if session_id != self._session:
                return  # late words of another conversation: never part of this answer
            message_id = getattr(update, "message_id", None)
            if self._fresh or (message_id is not None and message_id != self._message_id):
                # Text before a tool call or in an earlier message is the agent's commentary.
                self._parts, self._fresh = [], False
            self._message_id = message_id
            self._parts.append(getattr(update.content, "text", "") or "")
        elif kind in {"tool_call", "tool_call_update"}:
            self._watch(session_id, update)  # of any conversation, at any time
            if kind == "tool_call" and session_id == self._session:
                self._fresh = True

    def on_connect(self, conn: Any) -> None:
        pass


def _option_values(option: Any) -> tuple[str, str, list[str]]:
    opt = getattr(option, "root", option)
    values: list[str] = []
    for item in getattr(opt, "options", None) or []:
        group = getattr(item, "options", None)  # grouped selects nest their options
        values += [o.value for o in group] if group else [item.value]
    return str(opt.id), str(getattr(opt, "category", None) or opt.id), values


def _options(found: Any) -> dict[str, tuple[str, list[str]]]:
    """Category -> (option id, values it offers)."""
    return {cat: (oid, vals) for oid, cat, vals in map(_option_values, found or [])}


@dataclass
class _Answer:
    text: str
    usage: Usage
    session_id: str


@dataclass
class _Job:
    request: LLMRequest
    prompt: str
    session_id: str | None  # None: a new conversation
    done: Future[_Answer] = field(default_factory=Future)


_loop_lock = threading.Lock()
_loop: asyncio.AbstractEventLoop | None = None


def _agents_loop() -> asyncio.AbstractEventLoop:
    """The event loop all live agents run on, in a thread of its own."""
    global _loop
    with _loop_lock:
        if _loop is None:
            _loop = asyncio.new_event_loop()
            threading.Thread(target=_loop.run_forever, name="acp-agents", daemon=True).start()
        return _loop


class _Lane:
    """One live agent process and the conversations open in it. Used by one request at a time."""

    def __init__(self, agent: _Agent) -> None:
        self.sessions: dict[str, str] = {}  # what a conversation holds -> its id, oldest first
        self._loop = _agents_loop()
        self._jobs: asyncio.Queue[_Job | None] = asyncio.Queue()
        self._busy = False
        self._gone = threading.Event()  # the process and its children are dead
        self._served = asyncio.run_coroutine_threadsafe(
            agent.serve(self._jobs, self._gone), self._loop
        )

    @property
    def alive(self) -> bool:
        return not self._gone.is_set() and not self._served.cancelled()

    def ask(self, job: _Job) -> _Answer:
        self._busy = True
        self._loop.call_soon_threadsafe(self._jobs.put_nowait, job)
        while True:
            gone = not self.alive
            try:
                # In short waits: on Windows Ctrl-C reaches Python only between them.
                answer = job.done.result(ANSWER_POLL_S)
            except FutureTimeout:
                if gone:  # it died before it took the job, which nobody will answer
                    raise TransientError("agent đã thoát trước khi nhận yêu cầu") from None
                continue
            self._busy = False
            return answer

    def keep(self, holds: str, session_id: str) -> None:
        self.sessions[holds] = session_id
        while len(self.sessions) > MAX_SESSIONS:
            del self.sessions[next(iter(self.sessions))]

    def close(self) -> None:
        """Ends the agent, in the middle of a turn too, and waits until its process is gone."""
        if not self.alive:
            return
        if self._busy:
            self._served.cancel()
        else:
            self._loop.call_soon_threadsafe(self._jobs.put_nowait, None)
        # A provider may be collected on the loop's own thread, which has to do the ending.
        if asyncio._get_running_loop() is not self._loop:
            self._gone.wait(REAP_WAIT_S * 4)


class ACPProvider:
    """One ACP agent behind the provider interface (``complete`` is thread-safe)."""

    subscription = True

    def __init__(
        self,
        profile: ProviderProfile,
        *,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> None:
        if not profile.binary:
            raise coded(
                FatalProviderError(f"provider {profile.name}: thiếu `binary` của agent ACP"),
                "acp_no_binary",
                name=profile.name,
            )
        self.profile = profile
        self.name = profile.name
        self.prices = profile.prices
        limit = float(timeout if timeout is not None else profile.request_timeout())
        self._agent = _Agent(profile, child_env(env), limit)
        self._lanes: list[_Lane] = []  # idle ones
        self._lanes_lock = threading.Lock()
        # Whether this agent has reported token usage: only then does a turn without any prove
        # that no model was asked.
        self.metered = False

    def _check_asked(self, text: str, usage: Usage) -> None:
        """Raise when the agent ended its turn normally with a notice instead of an answer, or
        with one that says the vendor's filter stopped it.

        agy does this when the plan's quota is used up: a message, zero tokens, no error. Such
        text must not count as a translation with every line missing."""
        if usage.input_tokens or usage.output_tokens:
            self.metered = True
        if _BLOCKED.search(text):
            raise coded(
                RefusalError(f"{self.name}: bộ lọc nội dung đã chặn yêu cầu", usage),
                "agent_refused",
                name=self.name,
            )
        if usage.input_tokens or usage.output_tokens or _ANSWER.search(text):
            return
        cause = classify(self.name, text)
        if isinstance(cause, AccountError):
            raise cause
        if self.metered:
            notice = " ".join(text.split())[:300]
            raise coded(
                NoModelCallError(f"{self.name} không gọi model, chỉ báo: {notice}", notice),
                "agent_no_model_call",
                name=self.name,
                notice=notice,
            )

    def complete(self, request: LLMRequest) -> LLMResult:
        system, task = flatten(request.messages, json_mode=request.json_mode)
        prompt = "\n\n".join(
            p for p in (system and f"# Hướng dẫn\n{system}", task, ANSWER_RULE) if p
        )
        # An agent keeps its conversations open and its vendor caches them; one sent whole again
        # is not found in the cache (agy, measured 2026-12-24: 0% against 58-88%).
        *history, ask = request.messages
        setup = f"{request.model}\n{request.thinking}"
        holds = held(setup, history)
        started = time.monotonic()
        if self._agent.escaped is not None:  # after its last answer, with nobody waiting
            raise SandboxViolationError(self._agent.escaped)
        lane = self._take(holds)
        session_id = lane.sessions.pop(holds, None) if request.image is None else None
        if session_id is not None:  # it has everything but this ask
            rule = answer_rule(json_mode=request.json_mode)
            prompt = f"{ask.content}\n\n{rule}\n\n{ANSWER_RULE}"
        try:
            answer = lane.ask(_Job(request, prompt, session_id))
            text, usage = answer.text, answer.usage
            if not text.strip():
                raise coded(
                    TransientError(f"{self.name}: trả lời rỗng"),
                    "llm_empty_reply",
                    name=self.name,
                )
            self._check_asked(text, usage)
        except BaseException:
            lane.close()  # what its conversations hold now is unknown
            raise
        said = Message(role="assistant", content=text)
        if request.image is None:  # Text alone cannot identify an image conversation.
            lane.keep(held(setup, [*request.messages, said]), answer.session_id)
        with self._lanes_lock:
            self._lanes.append(lane)
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=text,
            usage=usage,
            finish_reason="stop",
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def list_models(self) -> list[str]:
        """The models a new session offers; nothing is prompted, so no quota is spent. Not behind
        the runner's gate: a running job holds it for minutes and the settings page would hang."""
        with tempfile.TemporaryDirectory(prefix="yomiflow-acp-", ignore_cleanup_errors=True) as tmp:
            return asyncio.run(self._agent.models(Path(tmp)))

    def _take(self, holds: str) -> _Lane:
        """An idle agent, the one whose conversation is ``holds`` if there is one."""
        with self._lanes_lock:
            self._lanes = [lane for lane in self._lanes if lane.alive]
            lane = next((x for x in self._lanes if holds in x.sessions), None)
            if lane is None and self._lanes:
                lane = self._lanes[0]
            if lane is not None:
                self._lanes.remove(lane)
                return lane
        lane = _Lane(self._agent)
        # Ended with this provider, or at exit.
        weakref.finalize(self, lane.close)
        return lane


class _Agent:
    """The agent's side of a provider, on the event loop. It never refers back to the provider,
    so a provider nobody uses any more is collected and ends its agents."""

    def __init__(self, profile: ProviderProfile, env: dict[str, str], timeout: float) -> None:
        self.profile = profile
        self.name = profile.name
        self._env = env
        self._timeout = timeout
        self.escaped: str | None = None  # a violation seen between two requests

    async def models(self, work: Path) -> list[str]:
        argv = resolve_argv([str(self.profile.binary), *self.profile.args], self._env.get("PATH"))
        stderr = _Tail()
        try:
            async with asyncio.timeout(min(self._timeout, MODEL_LIST_TIMEOUT_S)):
                async with self._spawn(_Client(work), argv, work, stderr) as (conn, _proc):
                    await self._hello(conn)
                    session = await conn.new_session(cwd=str(work))
        except TimeoutError:
            raise coded(
                TransientError(f"{self.name}: quá {MODEL_LIST_TIMEOUT_S:.0f}s không trả lời"),
                "llm_timeout",
                name=self.name,
                seconds=round(MODEL_LIST_TIMEOUT_S),
            ) from None
        except acp.RequestError as err:
            cause = classify(self.name, f"{err} {err.data or ''}")
            raise _crash_cause(self.name, stderr.text) or cause from None
        except ConnectionError:
            raise _crash_cause(self.name, stderr.text) or TransientError(
                f"{self.name}: agent ngắt kết nối ({stderr.text.strip()[-300:] or 'không rõ'})"
            ) from None
        options = {
            cat: vals for _oid, cat, vals in map(_option_values, session.config_options or [])
        }
        return list(options.get("model", []))

    async def serve(self, jobs: asyncio.Queue[_Job | None], gone: threading.Event) -> None:
        """One agent process answering ``jobs`` in order, until one fails, None comes, or the
        agent does something wrong or dies while it waits. ``gone`` is set when it has ended."""
        job: _Job | None = None
        try:
            job = await jobs.get()
            if job is None:
                return
            # An orphan the agent left behind may still sit in the folder (Windows then refuses
            # the delete); losing a temp folder is better than losing a paid-for answer.
            with tempfile.TemporaryDirectory(
                prefix="yomiflow-acp-", ignore_cleanup_errors=True
            ) as tmp:
                async with self._live(Path(tmp)) as (ask, idle):
                    while job is not None:
                        job.done.set_result(await ask(job))
                        job = None
                        job = await idle(jobs)
        except BaseException as exc:
            # Only now, with the process tree gone: a caller told of a violation may go on.
            if job is not None and not job.done.done():
                job.done.set_exception(exc)
            elif isinstance(exc, SandboxViolationError):
                self.escaped = str(exc)
        finally:
            gone.set()

    @contextlib.asynccontextmanager
    async def _live(
        self, work: Path
    ) -> AsyncIterator[
        tuple[
            Callable[[_Job], Awaitable[_Answer]],
            Callable[[asyncio.Queue[_Job | None]], Awaitable[_Job | None]],
        ]
    ]:
        argv = resolve_argv([str(self.profile.binary), *self.profile.args], self._env.get("PATH"))
        client = _Client(work)
        stderr = _Tail()

        async def idle(jobs: asyncio.Queue[_Job | None]) -> _Job | None:
            """The next job. The agent stays watched while it has none: a tool it still runs
            outside the folder ends it at once, as during an answer."""
            waits = [
                asyncio.ensure_future(jobs.get()),
                asyncio.ensure_future(client.violated.wait()),
                asyncio.ensure_future(_exited(proc)),
            ]
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if client.violation:
                    raise self._violation(client)
                if waits[0].done():
                    return cast("_Job | None", waits[0].result())
                return None  # it left by itself: the next request starts another
            finally:
                for task in waits:
                    task.cancel()
                await asyncio.gather(*waits, return_exceptions=True)

        async def ask(job: _Job) -> _Answer:
            stderr.clear()  # what it said about an earlier request explains nothing about this one
            async with asyncio.timeout(self._timeout):
                talk = asyncio.ensure_future(self._converse(conn, client, work, job))
                # The agent's exit, not EOF, ends the wait: a child it started may hold
                # its stdout open after it died.
                died = asyncio.ensure_future(_exited(proc))
                try:
                    await asyncio.wait({talk, died}, return_when=asyncio.FIRST_COMPLETED)
                    if talk.done():
                        return talk.result()
                    if client.violation:
                        raise self._violation(client)
                    raise ConnectionError(f"agent đã thoát với mã {proc.returncode}")
                finally:
                    for task in (talk, died):
                        task.cancel()
                    await asyncio.gather(talk, died, return_exceptions=True)

        try:
            async with self._spawn(client, argv, work, stderr) as (conn, proc):
                yield ask, idle
        except TimeoutError:
            if client.violation:  # the deadline fell while we were cancelling a violation
                raise self._violation(client) from None
            raise coded(
                TransientError(f"{self.name}: quá {self._timeout:.0f}s không trả lời"),
                "llm_timeout",
                name=self.name,
                seconds=round(self._timeout),
            ) from None
        except acp.RequestError as err:
            cause = classify(self.name, f"{err} {err.data or ''}")
            raise _crash_cause(self.name, stderr.text) or cause from None
        except ConnectionError:
            # The agent exited mid-turn; its stderr says why (quota, sign-in) if anything does.
            raise _crash_cause(self.name, stderr.text) or TransientError(
                f"{self.name}: agent ngắt kết nối ({stderr.text.strip()[-300:] or 'không rõ'})"
            ) from None

    @contextlib.asynccontextmanager
    async def _spawn(
        self, client: _Client, argv: list[str], work: Path, stderr: _Tail
    ) -> AsyncIterator[Any]:
        """The agent in its own process group, so the whole tree can be killed at once."""
        group: dict[str, Any] = (
            {"start_new_session": True}
            if os.name == "posix"
            else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=self._env,
                cwd=work,
                **group,
            )
        except FileNotFoundError:
            raise coded(
                FatalProviderError(
                    f"không tìm thấy lệnh {argv[0]!r}; cài agent chính chủ hoặc đặt `binary` trong "
                    f"[providers.{self.name}] của config.toml"
                ),
                "agent_not_found",
                cmd=argv[0],
                name=self.name,
            ) from None
        except OSError as err:
            raise coded(
                FatalProviderError(f"không chạy được {argv[0]!r}: {err.strerror}"),
                "agent_cannot_run",
                cmd=argv[0],
                reason=str(err.strerror),
            ) from None
        assert proc.stdin and proc.stdout and proc.stderr
        # Drained continuously: a full stderr pipe would block the agent mid-turn.
        drain = asyncio.ensure_future(stderr.drain(proc.stderr))
        # _Client implements only what we advertise; the library answers "method not found"
        # for anything else, which is right for a client without fs/terminal.
        conn = acp.connect_to_agent(cast("acp.Client", client), proc.stdin, proc.stdout)
        try:
            yield conn, proc
        finally:
            # Every answer was read, nothing to save: no grace period, and the agent's own
            # children go too (agy reports tools only once they are already running).
            _kill_tree(proc)
            with contextlib.suppress(BaseException):
                await conn.close()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(proc.wait(), REAP_WAIT_S)
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(drain, REAP_WAIT_S)

    def _violation(self, client: _Client) -> SandboxViolationError:
        logger.error("%s: dừng phiên ACP: %s", self.name, client.violation)
        return SandboxViolationError(
            f"{self.name}: agent dùng tool ngoài thư mục job ({client.violation}); "
            "đã hủy phiên và dừng lượt"
        )

    async def _hello(self, conn: Any) -> bool:
        hello = await conn.initialize(
            protocol_version=acp.PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(
                fs=FileSystemCapabilities(read_text_file=False, write_text_file=False),
                terminal=False,
            ),
            client_info=Implementation(name="YomiFlow", version=__version__),
        )

        return bool(hello.agent_capabilities.prompt_capabilities.image)

    async def _converse(self, conn: Any, client: _Client, work: Path, job: _Job) -> _Answer:
        if not client.greeted:
            client.images = await self._hello(conn)
            client.greeted = True
        blocks: list[TextContentBlock | ImageContentBlock] = [
            TextContentBlock(type="text", text=job.prompt)
        ]
        if job.request.image is not None:
            if not client.images:
                raise coded(FatalProviderError("Agent không hỗ trợ ảnh."), "image_unsupported")
            mime, data = job.request.image
            blocks.append(
                ImageContentBlock(
                    type="image", mime_type=mime, data=base64.b64encode(data).decode("ascii")
                )
            )
        session_id = job.session_id
        if session_id is None:
            session = await conn.new_session(cwd=str(work))
            await self._configure(conn, session, job.request)
            session_id = str(session.session_id)
        client.begin(session_id)
        turn = asyncio.ensure_future(conn.prompt(session_id=session_id, prompt=blocks))
        watch = asyncio.ensure_future(client.violated.wait())
        try:
            await asyncio.wait({turn, watch}, return_when=asyncio.FIRST_COMPLETED)
            if client.violation:
                # Polite cancel first; _spawn then kills the process tree regardless.
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(conn.cancel(session_id=session_id), CANCEL_WAIT_S)
                raise self._violation(client)
            response = turn.result()
        finally:
            for task in (turn, watch):
                task.cancel()
            with contextlib.suppress(BaseException):
                await asyncio.gather(turn, watch, return_exceptions=True)
            client.end()
        usage = _usage(response.usage)
        if response.stop_reason == "refusal":
            raise coded(
                RefusalError(f"{self.name}: agent từ chối yêu cầu", usage),
                "agent_refused",
                name=self.name,
            )
        if response.stop_reason in {"max_tokens", "max_turn_requests"}:
            raise TruncatedError(f"{self.name}: {response.stop_reason}", usage, client.text)
        if response.stop_reason == "cancelled":
            raise coded(
                TransientError(f"{self.name}: phiên bị hủy"), "agent_cancelled", name=self.name
            )
        if client.violation:  # a tool_call handled after the turn's response
            raise self._violation(client)
        return _Answer(client.text, usage, session_id)

    async def _configure(self, conn: Any, session: Any, request: LLMRequest) -> None:
        """Pick model and thought level through the session's advertised config options."""

        options = _options(session.config_options)

        async def choose(category: str, value: str) -> None:
            nonlocal options
            opt_id, values = options[category]
            if value not in values:
                raise coded(
                    FatalProviderError(
                        f"{self.name}: {category} {value!r} không hợp lệ; có: {', '.join(values)}"
                    ),
                    "agent_bad_option",
                    name=self.name,
                    option=category,
                    value=str(value),
                    choices=", ".join(values),
                )
            reply = await conn.set_config_option(
                config_id=opt_id, session_id=session.session_id, value=value
            )
            options = _options(reply.config_options)

        model, level = request.model, None
        if model not in {"", "default"}:
            models = options.get("model", ("", []))[1]
            match = LEVEL_SUFFIX.match(model)
            if model not in models and match and match[1] in models:
                model, level = match[1], match[2]
            if model not in models:
                raise coded(
                    FatalProviderError(
                        f"{self.name}: không có model {request.model!r}; có: {', '.join(models)}"
                    ),
                    "agent_unknown_model",
                    name=self.name,
                    model=request.model,
                    choices=", ".join(models),
                )
            await choose("model", model)
        # Read only now: the levels are those of the model just chosen, and some have none.
        if "thought_level" not in options:
            return
        if level is None:
            avail = options["thought_level"][1]
            # Agents like agy default to "high" when unset: "off" is said, or is low on a model
            # that cannot stop, so it never silently runs at high effort.
            asked = "low" if request.thinking == "off" else request.thinking
            stop = next((v for v in ("off", "none") if v in avail), None)
            level = stop if request.thinking == "off" and stop else nearest_effort(asked, avail)
        if level is not None:
            await choose("thought_level", level)


def _usage(raw: Any) -> Usage:
    if raw is None:
        return Usage()
    hit = int(raw.cached_read_tokens or 0)
    miss = int(raw.input_tokens or 0)  # agy reports cache reads apart from input
    return Usage(
        input_tokens=hit + miss,
        cache_hit_tokens=hit,
        cache_miss_tokens=miss,
        output_tokens=int(raw.output_tokens or 0),
        reasoning_tokens=int(raw.thought_tokens or 0),
    )
