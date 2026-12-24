"""How Claude Code is asked one question, and how its answer is read (ADR-0009).

The process, its limits and its errors are in ``llm/cli.py``. The flags were checked with a
stand-in server on this machine and with a real plan (2.1.351 and 2.1.358, 2026-12-24): no tool
is sent, and a second question reads the system prompt, ours included, from Anthropic's cache.
"""

from __future__ import annotations

import json
import shutil
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from yomiflow.infra.llm.types import Usage


def find_tool(name: str) -> str | None:
    """Where a vendor's program is: on PATH, else where its installer puts it. A new
    install is not on the PATH of an app that was already open, or was started from the dock."""
    if found := shutil.which(name):
        return found
    if Path(name).name != name:  # the user gave a path: it is there or it is not
        return None
    file = f"{name}.exe" if sys.platform == "win32" else name
    path = Path.home() / ".local" / "bin" / file
    return str(path) if path.is_file() else None


class ToolError(Exception):
    """What the tool itself said went wrong, and what it cost; ``llm/cli.py`` sorts it."""

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage or Usage()


def claude_argv(effort: str, system_file: str | None) -> list[str]:
    """No tools, MCP servers, plugins, CLAUDE.md or saved session, and none of the user's
    settings files: an ``env`` there could send the book to another server or bill a key. The
    tool's own system prompt stays; ours is added after it, where Anthropic's cache keeps it
    between scenes."""
    return [
        "-p",
        "--output-format",
        "json",
        "--tools",
        "",
        "--strict-mcp-config",
        "--safe-mode",
        "--setting-sources",
        "",
        "--no-session-persistence",
        "--exclude-dynamic-system-prompt-sections",
        "--effort",
        effort,
        *(["--append-system-prompt-file", system_file] if system_file else []),
    ]


def claude_env(env: Mapping[str, str]) -> dict[str, str]:
    """Without the switches that send Claude Code to a cloud account instead of the plan."""
    return {k: v for k, v in env.items() if not k.startswith("CLAUDE_CODE_USE_")}


def read_claude(stdout: str) -> tuple[str, Usage]:
    """(text, usage) from ``--output-format json``."""
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        raise ToolError(stdout) from None
    # One result object; versions that print every event end with it.
    if isinstance(data, list):
        data = next((e for e in reversed(data) if isinstance(e, dict)), {})
    if not isinstance(data, dict) or data.get("type") != "result":
        raise ToolError(stdout)
    text = str(data.get("result") or "")
    u = _table(data.get("usage"))
    hit = _int(u, "cache_read_input_tokens")
    miss = _int(u, "input_tokens") + _int(u, "cache_creation_input_tokens")
    usage = Usage(
        input_tokens=hit + miss,
        cache_hit_tokens=hit,
        cache_miss_tokens=miss,
        output_tokens=_int(u, "output_tokens"),
        reasoning_tokens=_int(_table(u.get("output_tokens_details")), "thinking_tokens"),
    )
    if data.get("stop_reason") == "refusal":  # comes with is_error, and words of its own
        raise ToolError(f"usage policy: {text}", usage)
    if data.get("is_error"):
        status = data.get("api_error_status")
        raise ToolError(
            f"HTTP {status}: {text}" if status else text or str(data.get("subtype")), usage
        )
    if data.get("stop_reason") == "max_tokens":
        raise ToolError("reply exceeded the maximum output token limit", usage)
    return text, usage


def _table(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _int(table: Mapping[str, Any], key: str) -> int:
    value = table.get(key)
    return int(value) if isinstance(value, int | float) else 0
