"""Codex kept open for a run: ``codex app-server``, the vendor's own JSON-RPC interface.

``codex exec`` starts a new session per request, and OpenAI's prompt cache follows the session:
of five consecutive scenes only the fixed part of the prompt was ever cached (measured
2026-12-24: 29.5k uncached input tokens). One live thread per chapter, asked scene after scene,
sent 4.1k for the same work, and the earlier turns are real turns instead of a flattened text.

A request continues the thread that already holds exactly its earlier messages; any other
request opens a new thread and hands it the earlier messages first. Threads are ephemeral:
nothing lands in the user's Codex history. Like every plan provider this launches the vendor's
unmodified binary and never touches its credentials (ADR-0009).
"""

from __future__ import annotations

import collections
import contextlib
import itertools
import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from yomiflow.infra.llm.cli import (
    QUOTA_HINT,
    QuotaExhaustedError,
    answer_rule,
    classify,
    kill_tree,
    resolve_argv,
    without_unknown,
)
from yomiflow.infra.llm.errors import (
    AccountError,
    FatalProviderError,
    LLMError,
    RefusalError,
    RequestRejectedError,
    TransientError,
)
from yomiflow.infra.llm.live import held
from yomiflow.infra.llm.types import LLMRequest, Message, Usage
from yomiflow.infra.llm.vendor_text import vendor_message
from yomiflow.shared.errors import coded

START_TIMEOUT_S = 60.0
CALL_TIMEOUT_S = 30.0  # bookkeeping calls answer at once; only a turn waits for the model
MAX_THREADS = 8  # live threads kept per process; the longest unused one goes first

# What each of Codex's own error names means here; any other one is read from its text.
_ERRORS: dict[str, type[LLMError]] = {
    "unauthorized": AccountError,
    "contextWindowExceeded": RequestRejectedError,
    "badRequest": RequestRejectedError,
    "modelNotFound": FatalProviderError,
    "cyberPolicy": RefusalError,
    "bioPolicy": RefusalError,
    "misalignmentPolicyViolation": RefusalError,
    "rateLimitExceeded": TransientError,
    "serverOverloaded": TransientError,
    "policyCapacityUnavailable": TransientError,
    "internalServerError": TransientError,
    "httpConnectionFailed": TransientError,
    "responseStreamConnectionFailed": TransientError,
    "responseStreamDisconnected": TransientError,
    "responseTooManyFailedAttempts": TransientError,
}


class CodexServerUnavailable(Exception):
    """This Codex cannot be used as a server (too old, or it changed): use ``codex exec``."""


class _Rejected(Exception):
    """The server answered a call with an error."""


class CodexServer:
    """One ``codex app-server`` process; ``turn`` may run in several threads at once."""

    def __init__(self, argv: Sequence[str], env: dict[str, str]) -> None:
        self._folder = tempfile.TemporaryDirectory(
            prefix="yomiflow-codex-", ignore_cleanup_errors=True
        )
        self.cwd = self._folder.name
        group: dict[str, Any] = (
            {"start_new_session": True}
            if os.name == "posix"
            else {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
        )
        try:
            self._proc = subprocess.Popen(
                resolve_argv(list(argv), env.get("PATH")),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self.cwd,
                env=env,
                text=True,
                encoding="utf-8",
                errors="replace",
                **group,
            )
        except FileNotFoundError:
            self._folder.cleanup()
            raise coded(
                FatalProviderError(
                    f"không tìm thấy lệnh {argv[0]!r}; cài CLI chính chủ hoặc đặt `binary` trong "
                    "[providers.<tên>] của config.toml"
                ),
                "cli_not_found",
                cmd=argv[0],
            ) from None
        self._ids = itertools.count(1)
        self._lock = threading.Lock()  # the maps below
        # Written by a thread of its own: a Codex that stops reading blocks that thread only,
        # and every caller still has its deadline.
        self._outbox: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._answers: dict[int, queue.SimpleQueue[dict[str, Any] | None]] = {}
        self._events: dict[str, queue.SimpleQueue[dict[str, Any] | None]] = {}
        self._spent: dict[str, dict[str, int]] = {}
        self._stderr: collections.deque[str] = collections.deque(maxlen=40)
        self.dead = False
        self._errors = threading.Thread(target=self._drain, name="codex-stderr", daemon=True)
        self._errors.start()
        threading.Thread(target=self._read, name="codex-stdout", daemon=True).start()
        self._writer = threading.Thread(target=self._write, name="codex-stdin", daemon=True)
        self._writer.start()

    def start(self) -> None:
        self.call(
            "initialize",
            {"clientInfo": {"name": "yomiflow", "title": "YomiFlow", "version": "1"}},
            START_TIMEOUT_S,
        )
        self._send({"method": "initialized"})

    def close(self) -> None:
        self._outbox.put(None)  # codex leaves by itself when its input ends
        try:
            self._proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            kill_tree(self._proc)
            with contextlib.suppress(subprocess.TimeoutExpired):
                self._proc.wait(timeout=5)
        self._folder.cleanup()

    def last_words(self) -> str:
        """What the process printed as errors, once it is gone."""
        self._errors.join(timeout=2)
        return "".join(self._stderr)

    # ------------------------------------------------------------------ protocol
    def call(
        self, method: str, params: dict[str, Any], timeout: float = CALL_TIMEOUT_S
    ) -> dict[str, Any]:
        """Send a request and wait for its result."""
        number = next(self._ids)
        box: queue.SimpleQueue[dict[str, Any] | None] = queue.SimpleQueue()
        with self._lock:
            if self.dead:
                raise self._gone()
            self._answers[number] = box
        self._send({"id": number, "method": method, "params": params})
        try:
            reply = box.get(timeout=timeout)
        except queue.Empty:
            # Bookkeeping answers at once: this process hangs, and would hang every later call.
            kill_tree(self._proc)
            raise TransientError(f"codex: {method} không trả lời") from None
        finally:
            with self._lock:
                self._answers.pop(number, None)
        if reply is None:
            raise self._gone()
        if "error" in reply:
            raise _Rejected(f"{method}: {vendor_message(reply['error'])}")
        result = reply.get("result")
        return result if isinstance(result, dict) else {}

    def _gone(self) -> TransientError:
        said = vendor_message(self.last_words().strip().rsplit("\n", 1)[-1])
        return TransientError(f"codex đã thoát giữa chừng ({said or 'không rõ lý do'})")

    def _send(self, message: dict[str, Any]) -> None:
        self._outbox.put(json.dumps(message, ensure_ascii=False) + "\n")

    def _write(self) -> None:
        stdin = self._proc.stdin
        assert stdin is not None
        with contextlib.suppress(OSError, ValueError):  # gone: the reader says so
            while (line := self._outbox.get()) is not None:
                stdin.write(line)
                stdin.flush()
        with contextlib.suppress(OSError, ValueError):
            stdin.close()

    def _drain(self) -> None:
        for line in self._proc.stderr or ():
            self._stderr.append(line)

    def _read(self) -> None:
        for line in self._proc.stdout or ():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                self._dispatch(message)
        with self._lock:
            self.dead = True
            waiting = [*self._answers.values(), *self._events.values()]
        for box in waiting:
            box.put(None)

    def _dispatch(self, message: dict[str, Any]) -> None:
        number, method = message.get("id"), message.get("method")
        if method is None:
            with self._lock:
                box = self._answers.get(number) if isinstance(number, int) else None
        elif number is not None:
            # Codex asks the client something (approve a command, a question to the user):
            # translating needs none of it, so the answer is always no.
            self._send({"id": number, "error": {"code": -32601, "message": "not supported"}})
            return
        else:
            with self._lock:
                box = self._events.get(str((message.get("params") or {}).get("threadId")))
        if box is not None:
            box.put(message)

    # ------------------------------------------------------------------ threads
    def open_thread(self, model: str, system: str, history: Sequence[Message]) -> str:
        """A new thread that already holds ``history``; nothing is sent to the model yet."""
        params: dict[str, Any] = {
            "cwd": self.cwd,
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "ephemeral": True,
            "modelProvider": "openai",  # the plan, whatever the user's own config.toml says
            "serviceTier": "default",  # never the faster tier, which burns the quota sooner
            "developerInstructions": system,
        }
        if model not in {"", "default"}:
            params["model"] = model
        thread = str(self.call("thread/start", params)["thread"]["id"])
        with self._lock:
            self._events[thread] = queue.SimpleQueue()
        if history:
            self.call(
                "thread/inject_items", {"threadId": thread, "items": [_item(m) for m in history]}
            )
        return thread

    def drop_thread(self, thread: str) -> None:
        with self._lock:
            self._events.pop(thread, None)
            self._spent.pop(thread, None)
        with contextlib.suppress(_Rejected, LLMError):
            self.call("thread/unsubscribe", {"threadId": thread})

    def turn(self, thread: str, text: str, effort: str, timeout: float) -> tuple[str, Usage]:
        """Ask ``text`` in ``thread``; the answer and what it used."""
        events = self._events[thread]
        started = self.call(
            "turn/start",
            {"threadId": thread, "input": [{"type": "text", "text": text}], "effort": effort},
            min(timeout, CALL_TIMEOUT_S),
        )
        turn = started["turn"]["id"]
        deadline = time.monotonic() + timeout
        answer, total = "", self._spent.get(thread, {})
        before = total
        while True:
            try:
                event = events.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                with contextlib.suppress(_Rejected, LLMError):
                    self.call("turn/interrupt", {"threadId": thread, "turnId": turn})
                raise coded(
                    TransientError(f"codex: quá {timeout:.0f}s không trả lời"),
                    "llm_timeout",
                    name="codex",
                    seconds=round(timeout),
                ) from None
            if event is None:
                raise self._gone()
            method, params = event.get("method"), event.get("params") or {}
            if method == "thread/tokenUsage/updated":
                total = (params.get("tokenUsage") or {}).get("total") or total
            elif method == "item/completed":
                item = params.get("item") or {}
                if item.get("type") == "agentMessage":
                    answer = str(item.get("text") or "")
            elif method == "turn/completed" and (params.get("turn") or {}).get("id") == turn:
                self._spent[thread] = total
                if params["turn"].get("status") != "completed":
                    raise _turn_error(params["turn"].get("error") or {})
                return answer, _usage(before, total)


def _item(message: Message) -> dict[str, Any]:
    kind = "input_text" if message.role == "user" else "output_text"
    return {
        "type": "message",
        "role": message.role,
        "content": [{"type": kind, "text": message.content}],
    }


def _usage(before: dict[str, int], after: dict[str, int]) -> Usage:
    def spent(name: str) -> int:
        return max(0, int(after.get(name) or 0) - int(before.get(name) or 0))

    total, hit = spent("inputTokens"), spent("cachedInputTokens")
    return Usage(
        input_tokens=total,
        cache_hit_tokens=hit,
        cache_miss_tokens=max(0, total - hit),
        output_tokens=spent("outputTokens"),
        reasoning_tokens=spent("reasoningOutputTokens"),
    )


def _turn_error(error: dict[str, Any]) -> LLMError:
    said = vendor_message(error)
    info = error.get("codexErrorInfo")
    name = str(next(iter(info), "")) if isinstance(info, dict) else str(info or "")
    if name.endswith("LimitExceeded") and name != "rateLimitExceeded":
        return QuotaExhaustedError(f"codex: {QUOTA_HINT} ({said})")
    kind = _ERRORS.get(name)
    return kind(f"codex: {said or name}") if kind else classify("codex", said or name)


# --------------------------------------------------------------------------- requests → threads
@dataclass
class _Thread:
    id: str
    holds: str  # digest of the system text, the model and every message in it
    used: float
    busy: bool = False


class CodexSessions:
    """Chat requests over live Codex threads (``complete`` is thread-safe)."""

    def __init__(self, base: Sequence[str], switches: Sequence[str], env: dict[str, str]) -> None:
        self._base = list(base)  # the binary and the user's own args
        self._switches = list(switches)  # ``key=value`` of Codex's config
        self._env = env
        self._lock = threading.Lock()
        self._server: CodexServer | None = None
        self._close_server: Callable[[], object] | None = None
        self._threads: list[_Thread] = []

    def complete(self, request: LLMRequest, timeout: float) -> tuple[str, Usage]:
        system = "\n\n".join(m.content for m in request.messages if m.role == "system")
        *history, ask = [m for m in request.messages if m.role != "system"]
        try:
            server, thread = self._take(request.model, system, history)
        except (_Rejected, KeyError, TypeError) as exc:
            raise CodexServerUnavailable(str(exc)) from exc
        effort = "low" if request.thinking == "off" else request.thinking  # its lowest level
        text = f"{ask.content}\n\n{answer_rule(json_mode=request.json_mode)}"
        try:
            answer, usage = server.turn(thread.id, text, effort, timeout)
        except BaseException as exc:
            with self._lock:  # what the thread holds now is unknown: never continue it
                self._threads = [t for t in self._threads if t is not thread]
            if not server.dead:
                server.drop_thread(thread.id)
            if isinstance(exc, _Rejected):
                raise TransientError(f"codex: {exc}") from exc
            raise
        said = Message(role="assistant", content=answer)
        holds = held(f"{request.model}\n{system}", [*history, ask, said])
        with self._lock:  # never idle under its old contents
            thread.holds, thread.used, thread.busy = holds, time.monotonic(), False
        return answer, usage

    def _take(
        self, model: str, system: str, history: Sequence[Message]
    ) -> tuple[CodexServer, _Thread]:
        """The thread holding ``history``, or a new one given it."""
        holds = held(f"{model}\n{system}", history)
        with self._lock:
            server = self._running()
            for known in self._threads:
                if known.holds == holds and not known.busy:
                    known.busy = True
                    return server, known
            idle = sorted((t for t in self._threads if not t.busy), key=lambda t: t.used)
            old = idle[: max(0, len(self._threads) - MAX_THREADS + 1)]
            self._threads = [t for t in self._threads if t not in old]
        for gone in old:
            server.drop_thread(gone.id)
        thread = _Thread(server.open_thread(model, system, history), holds, 0.0, busy=True)
        with self._lock:
            self._threads.append(thread)
        return server, thread

    def _running(self) -> CodexServer:
        if self._server is not None and not self._server.dead:
            return self._server
        if self._close_server is not None:  # it died: its pipes, threads and folder are left
            self._close_server()
            self._close_server = None
        self._threads = []
        switches = [*self._switches, *self._user_mcp_off()]
        while True:
            argv = [*self._base, "app-server", *(a for s in switches for a in ("-c", s))]
            server = CodexServer(argv, self._env)
            try:
                server.start()
            except (_Rejected, TransientError) as exc:
                words = server.last_words() if server.dead else str(exc)
                server.close()
                left = without_unknown(switches, words)
                if left is None:
                    raise CodexServerUnavailable(words.strip()[-300:]) from exc
                switches = left
                continue
            except BaseException:
                server.close()
                raise
            self._switches = [s for s in switches if not s.startswith("mcp_servers.")]
            self._server = server
            # Closed with this object, or at exit; the reader threads only know the server.
            self._close_server = weakref.finalize(self, server.close)
            return server

    def _user_mcp_off(self) -> list[str]:
        """Switches for the MCP servers of the user's own Codex config: unlike ``codex exec``,
        the server has no flag to ignore that file, and a book needs none of those tools."""
        try:
            done = subprocess.run(
                resolve_argv([*self._base, "mcp", "list", "--json"], self._env.get("PATH")),
                capture_output=True,
                text=True,
                encoding="utf-8",
                env=self._env,
                cwd=Path(tempfile.gettempdir()),
                timeout=CALL_TIMEOUT_S,
                check=False,
            )
            names = [str(s["name"]) for s in json.loads(done.stdout)]
        except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError) as exc:
            raise CodexServerUnavailable(f"mcp list: {type(exc).__name__}") from exc
        if not all(re.fullmatch(r"[\w-]+", n) for n in names):
            raise CodexServerUnavailable("tên MCP server không tắt được qua tham số")
        return [f"mcp_servers.{n}.enabled=false" for n in names]
