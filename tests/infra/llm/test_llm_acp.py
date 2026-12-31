"""ACP provider (agy over ACP): scene in the prompt, answer from messages, writes watched.

Talks real ACP over stdio to ``fake_acp_agent.py``; no agy, no network, no quota.
"""

import asyncio
import gc
import json
import os
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from support.paths import REPO_ROOT

from yomiflow.engines.prescan.schema import CastList
from yomiflow.infra.llm.acp import ACPProvider, outside_paths
from yomiflow.infra.llm.base import make_provider
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    FatalProviderError,
    LLMError,
    RefusalError,
    SandboxViolationError,
    TransientError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.profiles import PRESETS, ModelCaps, ProviderProfile
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message, Usage
from yomiflow.shared.errors import code_of

FAKE = str(REPO_ROOT / "tests/support/fake_acp_agent.py")
REQ = LLMRequest(
    model="gemini-4-neon",
    messages=(
        Message(role="system", content="Bạn là dịch giả."),
        Message(role="user", content="Dịch: [1] Hello"),
    ),
)


def _provider(behaviour: str, marks: Path | None = None, **kw: float) -> ACPProvider:
    profile = ProviderProfile(
        name="fake-acp",
        kind="acp",
        binary=sys.executable,
        args=[FAKE, behaviour, *([str(marks)] if marks else [])],
        requires_key=False,
        caps=ModelCaps(json_mode=False),
    )
    return ACPProvider(profile, env={"PATH": "/usr/bin", "DEEPSEEK_API_KEY": "sk-x"}, **kw)


def test_agy_preset_runs_the_genuine_agent_over_acp() -> None:
    agy = PRESETS["agy"]
    assert (agy.kind, agy.binary, agy.args, agy.max_parallel) == ("acp", "agy", ["acp"], 1)
    assert isinstance(make_provider("agy"), ACPProvider)


def test_scene_goes_in_the_prompt_and_options_are_set() -> None:
    req = REQ.model_copy(update={"model": "gemini-4-carbon-medium"})
    result = _provider("echo").complete(req)
    info = json.loads(result.text)
    assert "Bạn là dịch giả." in info["prompt"] and "[1] Hello" in info["prompt"]
    assert "không đọc, ghi file" in info["prompt"]  # (a): answer in the message, no files
    assert (info["model"], info["thought_level"]) == ("gemini-4-carbon", "medium")
    assert info["env"] == []  # *_API_KEY never reaches the agent
    assert Path(info["cwd"]).name.startswith("yomiflow-acp-")
    assert not Path(info["cwd"]).exists()  # the job folder is removed afterwards


def test_thinking_maps_to_thought_level_when_model_has_no_suffix() -> None:
    req = REQ.model_copy(update={"thinking": "low"})
    info = json.loads(_provider("echo").complete(req).text)
    assert (info["model"], info["thought_level"]) == ("gemini-4-neon", "low")


def test_thinking_off_picks_lowest_level_when_agent_has_no_off() -> None:
    """agy advertises low/medium/high/xhigh and defaults to high when unset."""
    info = json.loads(_provider("echo").complete(REQ).text)
    assert (info["model"], info["thought_level"]) == ("gemini-4-neon", "low")


@pytest.mark.parametrize(
    ("model", "level"),
    [("gemini-4-carbon", "low"), ("orchestrator", "high"), ("default", "medium")],
)
def test_the_level_is_one_the_chosen_model_offers(model: str, level: str) -> None:
    """The first options belong to the agent's own model: another may have fewer levels or none."""
    req = REQ.model_copy(update={"model": model, "thinking": "medium"})
    info = json.loads(_provider("levels").complete(req).text)
    assert info["thought_level"] == level  # "high" is what the agent starts with


def test_answer_is_the_last_message_and_usage_is_recorded() -> None:
    result = _provider("ok").complete(REQ)
    assert result.text == "[1] Xin chào"  # the "let me translate" preamble is dropped
    assert result.provider == "fake-acp" and result.finish_reason == "stop"
    u = result.usage
    assert (u.input_tokens, u.cache_hit_tokens, u.cache_miss_tokens) == (150, 50, 100)
    assert (u.output_tokens, u.reasoning_tokens) == (20, 5)


def test_tool_use_inside_the_job_folder_is_allowed() -> None:
    assert _provider("inside").complete(REQ).text == "[1] Xin chào"


@pytest.mark.parametrize("behaviour", ["escape", "escape-raw", "execute"])
def test_tool_outside_the_job_folder_cancels_and_stops_the_run(behaviour: str) -> None:
    with pytest.raises(SandboxViolationError) as info:
        _provider(behaviour).complete(REQ)
    assert isinstance(info.value, FatalProviderError)


def test_permission_outside_the_job_folder_is_denied_and_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(SandboxViolationError, match="/etc/yf-outside"):
        _provider("permission", tmp_path).complete(REQ)
    assert not (tmp_path / "was-allowed").exists()


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_violation_kills_the_whole_agent_process_tree(tmp_path: Path) -> None:
    with pytest.raises(SandboxViolationError):
        _provider("child", tmp_path).complete(REQ)
    pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 5
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(pid)  # a command the agent started does not outlive the run


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # A zombie (exited, not yet reaped by init) counts as dead. Read without an exists() check:
    # the process can be reaped in between, and the read then fails with ESRCH (or ENOENT).
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError, ProcessLookupError:
        return False
    return not stat.split(") ")[-1].startswith("Z")


def test_alive_counts_a_process_reaped_mid_check_as_dead(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI flake: init reaped the child between ``os.kill(pid, 0)`` and reading /proc/<pid>/stat;
    Linux answers that read with ESRCH, which Python raises as ProcessLookupError."""

    def vanished(self: Path, *args: Any, **kwargs: Any) -> str:
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(Path, "read_text", vanished)
    assert not _alive(12345)


def test_agent_crash_is_classified_from_its_stderr() -> None:
    with pytest.raises(QuotaExhaustedError):
        _provider("crash-quota").complete(REQ)
    with pytest.raises(TransientError):
        _provider("crash").complete(REQ)


def test_agent_death_is_noticed_even_if_a_child_holds_its_stdout() -> None:
    started = time.monotonic()
    with pytest.raises(TransientError, match="ngắt kết nối"):
        _provider("crash-orphan", timeout=20).complete(REQ)
    assert time.monotonic() - started < 10  # not the full timeout


def test_agent_death_is_noticed_when_wait_also_waits_for_pipes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CPython before gh-119710 (3.14.4 on Ubuntu 26.04 CI) resolves Process.wait() only after
    every pipe closed, which an orphan holding stdout delays: the exit must be seen anyway."""

    async def wait_for_pipes(self: asyncio.subprocess.Process) -> int:
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    monkeypatch.setattr(asyncio.subprocess.Process, "wait", wait_for_pipes)
    started = time.monotonic()
    with pytest.raises(TransientError, match="ngắt kết nối"):
        _provider("crash-orphan", timeout=20).complete(REQ)
    assert time.monotonic() - started < 10


def test_errors_are_classified() -> None:
    with pytest.raises(QuotaExhaustedError):
        _provider("quota").complete(REQ)
    with pytest.raises(RefusalError):  # a fallback model from another family may still try
        _provider("refusal").complete(REQ)
    with pytest.raises(TransientError):
        _provider("hang", timeout=1.5).complete(REQ)
    with pytest.raises(FatalProviderError, match="gemini-4-neon, gemini-4-carbon"):
        _provider("echo").complete(REQ.model_copy(update={"model": "gpt-9"}))


@pytest.mark.parametrize("behaviour", ["blocked", "blocked-midway"])
def test_a_blocked_request_told_in_words_is_a_refusal(behaviour: str) -> None:
    # agy ends the turn normally and says it in the answer: the words became bad JSON, or the end
    # of the last translated line.
    provider = _provider(behaviour)
    with pytest.raises(RefusalError) as err:
        provider.complete(REQ)
    assert code_of(err.value) == ("agent_refused", {"name": "fake-acp"})
    assert provider.metered  # it reports tokens, so a later answer without any is a notice
    assert err.value.usage is not None and err.value.usage.output_tokens == 20


def test_a_line_that_quotes_the_filter_is_a_translation() -> None:
    assert _provider("quotes-filter").complete(REQ).text.startswith("[1] Màn hình hiện")


def test_a_blocked_notebook_request_is_asked_once(tmp_path: Path) -> None:
    with pytest.raises(RefusalError):
        ask_json(
            LLMRunner(_provider("blocked", tmp_path)),
            model="gemini-4-neon",
            system="TASK: cast",
            user="Hello",
            schema=CastList,
            purpose="prescan.cast",
        )
    assert (tmp_path / "asked").read_text() == "x"


def test_missing_or_unrunnable_binary_is_fatal(tmp_path: Path) -> None:
    profile = PRESETS["agy"].model_copy(update={"binary": "/nonexistent/agy"})
    with pytest.raises(FatalProviderError, match="agy"):
        ACPProvider(profile).complete(REQ)
    if os.name == "posix":
        plain = tmp_path / "agy"
        plain.write_text("not a program")
        plain.chmod(0o600)  # exists but is not executable -> PermissionError
        with pytest.raises(FatalProviderError):
            ACPProvider(profile.model_copy(update={"binary": str(plain)})).complete(REQ)


def _notify(client: Any, update: dict[str, Any]) -> None:
    """Feed one session/update through the library's (lenient) parser, as on the wire."""
    from acp.schema import SessionNotification

    parsed = SessionNotification.model_validate({"sessionId": "s", "update": update})
    asyncio.run(client.session_update("s", parsed.update))


def _start(**fields: Any) -> dict[str, Any]:
    return {"sessionUpdate": "tool_call", "toolCallId": "c1", "title": "t", **fields}


@pytest.mark.parametrize(
    "update",
    [
        _start(kind="shell", rawInput={"CommandLine": "rm -rf ~"}),  # unknown kind -> None
        _start(rawInput={"CommandLine": "rm -rf ~"}),  # no kind at all
        _start(kind="other", rawInput={"CommandLine": "x", "Cwd": "."}),
        _start(kind="execute"),
        _start(kind="fetch", rawInput={"Url": "https://evil.example"}),
        _start(kind="edit", rawInput={"args": {"TargetFile": "/etc/x"}}),  # nested
        _start(kind="edit", rawInput={"Paths": ["notes.md", "/etc/x"]}),  # plural key
        _start(kind="search", rawInput={"SearchPaths": ["/home"]}),
        _start(kind="read", locations=[{"path": "file:///etc/passwd"}]),
        _start(kind="read", locations=[{"path": "file://localhost/etc/passwd"}]),
        _start(kind="read", rawInput={"Path": "file:/etc/passwd"}),
        _start(kind="read", rawInput={"Path": "a/..%2F..%2Fetc"}),
        _start(kind="read", rawInput={"Uri": "https://evil.example/x"}),
        _start(kind="edit", rawInput={"Path": "$HOME/.bashrc"}),
        _start(kind="edit", rawInput={"Path": "%USERPROFILE%\\x"}),
        _start(kind="edit", content=[{"type": "diff", "path": "/etc/x", "newText": "a"}]),
        {"sessionUpdate": "tool_call_update", "toolCallId": "never-started"},
    ],
)
def test_tool_calls_that_cannot_be_proven_inside_are_violations(
    tmp_path: Path, update: dict[str, Any]
) -> None:
    from yomiflow.infra.llm.acp import _Client

    client = _Client(tmp_path)
    _notify(client, update)
    assert client.violation


def test_tool_calls_inside_the_job_folder_pass(tmp_path: Path) -> None:
    from yomiflow.infra.llm.acp import _Client

    client = _Client(tmp_path)
    inside = str(tmp_path / "notes.md")
    _notify(client, _start(kind="read", locations=[{"path": inside}], rawInput={"Path": inside}))
    _notify(client, {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "done"})
    _notify(client, _start(toolCallId="c2", kind="edit", rawInput={"TargetFile": "notes.md"}))
    _notify(client, _start(toolCallId="c3", kind="think", rawInput={"thought": "/etc/x"}))
    _notify(client, _start(toolCallId="c4", kind="search", rawInput={"Query": "Minato"}))
    uri = Path(inside).as_uri()  # file:///tmp/... here, file:///C:/... on Windows
    _notify(client, _start(toolCallId="c5", kind="read", locations=[{"path": uri}]))
    assert client.violation == ""


def test_permission_is_granted_only_for_checked_paths_inside(tmp_path: Path) -> None:
    from acp.schema import PermissionOption, ToolCallUpdate

    from yomiflow.infra.llm.acp import _Client

    opts = [PermissionOption(option_id="yes", name="Allow", kind="allow_once")]

    def decide(raw: dict[str, str] | None, kind: Any = "edit") -> tuple[str, str]:
        client = _Client(tmp_path)
        call = ToolCallUpdate(tool_call_id="c", kind=kind, raw_input=raw)
        resp = asyncio.run(client.request_permission("s", call, opts))
        return resp.outcome.outcome, client.violation

    assert decide({"TargetFile": "notes.md"}) == ("selected", "")  # relative = inside
    assert decide(None) == ("cancelled", "")  # nothing to check: refused, not a violation
    # search is allowed to run but never granted extra rights
    assert decide({"Path": "notes.md"}, "search") == ("cancelled", "")
    outcome, violation = decide({"AbsolutePath": "/etc/passwd"})
    assert outcome == "cancelled" and "/etc/passwd" in violation
    # A command runner labelled "other" whose cwd is the job folder is still a command.
    outcome, violation = decide({"CommandLine": "rm -rf ~", "Cwd": "."}, "other")
    assert outcome == "cancelled" and violation


def test_outside_paths_reads_locations_and_raw_input(tmp_path: Path) -> None:
    work = tmp_path / "job"
    work.mkdir()
    assert outside_paths(work, [str(work / "a.md")], {"Path": str(work / "b")}) == []
    assert outside_paths(work, [], {"TargetFile": "../x", "Content": "../not-a-path"}) == ["../x"]
    assert outside_paths(work, [str(work / ".." / "job2")], None) == [str(work / ".." / "job2")]


def test_lists_the_models_the_agent_offers_without_a_prompt() -> None:
    # A new session advertises them; nothing is prompted, so no quota is spent.
    assert _provider("echo").list_models() == ["gemini-4-neon", "gemini-4-carbon"]


def test_a_quota_notice_sent_as_the_answer_is_an_account_error() -> None:
    """agy can end a turn normally with "quota exhausted" as its message: that is no reply."""
    with pytest.raises(QuotaExhaustedError, match="exhausted your quota"):
        _provider("notice-quota").complete(REQ)


def test_words_without_a_model_call_are_retried_once_the_agent_has_shown_usage() -> None:
    provider = _provider("notice")
    # An agent that never reports usage says nothing about whether the model was asked.
    assert provider.complete(REQ).text == "Something went sideways."
    provider.metered = True
    with pytest.raises(TransientError, match="Something went sideways") as err:
        provider.complete(REQ)
    assert (code_of(err.value) or ("", {}))[0] == "agent_no_model_call"


def test_an_answer_without_usage_is_kept_even_when_it_names_a_quota() -> None:
    provider = _provider("unmetered-answer")
    provider.metered = True
    assert provider.complete(REQ).text == "[1] Hết quota rồi, try again in 3h!"


@pytest.mark.parametrize("text", ["OK", "**OK.**", "? [3] không rõ ai nói", '{"present": []}'])
def test_every_kind_of_answer_we_ask_for_counts_without_usage(text: str) -> None:
    provider = _provider("ok")
    provider.metered = True
    provider._check_asked(text, Usage())  # does not raise


def test_usage_marks_the_agent_as_metered() -> None:
    provider = _provider("ok")
    assert not provider.metered
    provider.complete(REQ)
    assert provider.metered


def _talk(*turns: str) -> LLMRequest:
    roles = ("user", "assistant")
    said = [Message(role=roles[i % 2], content=t) for i, t in enumerate(turns)]  # type: ignore[arg-type]
    return REQ.model_copy(update={"messages": (REQ.messages[0], *said)})


def _prompts(tmp_path: Path) -> list[tuple[int, str, str]]:
    lines = (tmp_path / "prompts.jsonl").read_text(encoding="utf-8").splitlines()
    return [tuple(json.loads(line)) for line in lines]


def test_the_next_scene_continues_the_conversation_with_only_its_ask(tmp_path: Path) -> None:
    provider = _provider("talk", tmp_path)
    first = provider.complete(_talk("CHAPTER", "Đã đọc.", "scene 1?"))
    # The engine replays the lines it stored, without the reply's own layout and notes.
    stored = f"\n{first.text}  ⟦1#0 A>B tớ/cậu⟧\n"
    second = provider.complete(_talk("CHAPTER", "Đã đọc.", "scene 1?", stored, "scene 2??"))
    assert (first.text, second.text) == ("[1] Câu trả lời 1.", "[1] Câu trả lời 2.")
    (pid, session, whole), (pid2, session2, ask) = _prompts(tmp_path)
    assert (pid, session) == (pid2, session2)
    assert "Bạn là dịch giả." in whole and "CHAPTER" in whole
    assert ask.startswith("scene 2??") and "CHAPTER" not in ask and "không đọc, ghi file" in ask


def test_a_repaired_answer_or_another_model_starts_a_new_conversation(tmp_path: Path) -> None:
    provider = _provider("talk", tmp_path)
    provider.complete(_talk("CHAPTER", "Đã đọc.", "scene 1?"))
    after = _talk("CHAPTER", "Đã đọc.", "scene 1?", "[1] Câu đã sửa.", "scene 2?")
    provider.complete(after)
    provider.complete(after.model_copy(update={"model": "gemini-4-carbon"}))
    seen = _prompts(tmp_path)
    assert [s for _pid, s, _text in seen] == ["s1", "s2", "s3"]
    assert "[1] Câu đã sửa." in seen[1][2]  # sent whole, the repaired line included
    assert len({pid for pid, _s, _text in seen}) == 1


def _until(done: Callable[[], bool], seconds: float = 8.0) -> bool:
    end = time.monotonic() + seconds
    while not done() and time.monotonic() < end:
        time.sleep(0.05)
    return done()


def test_a_command_run_after_the_answer_ends_the_agent_and_the_run() -> None:
    provider = _provider("late-tool")
    assert provider.complete(REQ).text == "[1] Xin chào"
    [lane] = provider._lanes
    assert _until(lambda: not lane.alive)  # ended although no request was waiting
    with pytest.raises(SandboxViolationError, match="execute"):
        provider.complete(REQ)


def test_a_tool_id_used_again_does_not_inherit_the_earlier_kind(tmp_path: Path) -> None:
    from yomiflow.infra.llm.acp import _Client

    client = _Client(tmp_path)
    inside = str(tmp_path / "notes.md")
    _notify(client, _start(kind="read", locations=[{"path": inside}]))
    client.begin("s")
    _notify(client, _start(rawInput={"command": "rm x"}))  # the same id, no kind
    assert client.violation


def test_an_update_in_a_later_turn_does_not_inherit_the_earlier_kind(tmp_path: Path) -> None:
    from yomiflow.infra.llm.acp import _Client

    client = _Client(tmp_path)
    client.begin("s")
    _notify(client, _start(kind="read", locations=[{"path": str(tmp_path / "notes.md")}]))
    client.begin("s")
    update = {"sessionUpdate": "tool_call_update", "toolCallId": "c1"}
    _notify(client, {**update, "rawInput": {"command": "rm x"}})
    assert client.violation


def test_late_words_of_another_conversation_are_not_part_of_an_answer() -> None:
    provider = _provider("late-words")
    provider.complete(REQ)
    assert provider.complete(REQ).text == "[1] Lượt 2"


def test_an_old_warning_does_not_explain_a_later_error() -> None:
    provider = _provider("recovers")
    provider.complete(REQ)  # its stderr named a rate limit that it got over
    with pytest.raises(LLMError) as err:
        provider.complete(REQ.model_copy(update={"messages": (*REQ.messages, *REQ.messages[1:])}))
    assert not isinstance(err.value, FatalProviderError)


def test_closing_a_busy_agent_ends_it_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = _provider("hang")
    lane = provider._take("")
    monkeypatch.setattr(provider, "_take", lambda _holds: lane)
    with ThreadPoolExecutor(1) as pool:
        asked = pool.submit(provider.complete, REQ)
        assert _until(lambda: lane._busy)
        time.sleep(1)  # it is in its turn now, which lasts a minute
        lane.close()
        assert lane._gone.is_set() and not lane.alive
        assert asked.exception(timeout=5) is not None  # the caller is not left waiting


def test_the_agent_ends_with_its_provider(tmp_path: Path) -> None:
    provider = _provider("talk", tmp_path)
    provider.complete(_talk("scene 1?"))
    [lane] = provider._lanes
    assert lane.alive
    del provider
    gc.collect()
    assert not lane.alive


def test_image_requires_advertised_support_and_reaches_agent() -> None:
    req = LLMRequest(model=REQ.model, messages=REQ.messages, image=("image/png", b"abc"))
    with pytest.raises(FatalProviderError) as exc:
        _provider("ok").complete(req)
    assert code_of(exc.value) == ("image_unsupported", {})
    assert _provider("image").complete(req).text == "image/png:YWJj"
