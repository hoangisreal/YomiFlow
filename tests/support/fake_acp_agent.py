"""A scripted ACP agent for offline tests of llm/acp.py, spoken to over real stdio.

``python fake_acp_agent.py <behaviour>``; it advertises agy's config options (model,
thought_level) and acts out one behaviour per prompt. No network, no model.
"""

import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import acp
from acp.schema import (
    AgentMessageChunk,
    ConfigOptionUpdate,
    InitializeResponse,
    NewSessionResponse,
    PermissionOption,
    PromptResponse,
    SessionConfigOptionSelect,
    SessionConfigSelectOption,
    SetSessionConfigOptionResponse,
    TextContentBlock,
    ToolCallLocation,
    ToolCallStart,
    ToolCallUpdate,
    Usage,
)

MODELS = ["gemini-4-neon", "gemini-4-carbon"]
LEVELS = ["low", "medium", "high", "xhigh"]
# Behaviour "levels": the options follow the model, as in agy; this one cannot be told.
PLAIN = "orchestrator"
BY_MODEL = {MODELS[0]: LEVELS, MODELS[1]: ["low", "high"], PLAIN: []}


def _select(opt_id: str, values: list[str], current: str) -> SessionConfigOptionSelect:
    return SessionConfigOptionSelect(
        id=opt_id,
        name=opt_id,
        category=opt_id,
        type="select",
        current_value=current,
        options=[SessionConfigSelectOption(value=v, name=v) for v in values],
    )


# What agy sends as an ordinary answer when Google's filter stops a request (2026-12-30).
BLOCKED = (
    "\n⚠ agent executor error: generating and executing: A response attempt was blocked by content "
    "safety filters: The prompt could not be submitted. Try rephrasing the prompt."
)


class FakeAgent:
    def __init__(self, behaviour: str, marks: Path | None) -> None:
        self.behaviour = behaviour
        self.marks = marks  # where to leave evidence for the test (its tmp_path)
        self.values = {"model": MODELS[0], "thought_level": "high"}
        self.cwd = ""
        self.sessions = 0
        self.session = ""  # of the prompt being answered
        self.turns = 0
        self.later: list[asyncio.Task[None]] = []
        self.cancelled = asyncio.Event()
        self.conn: Any = None

    def on_connect(self, conn: Any) -> None:
        self.conn = conn

    def _options(self) -> list[Any]:
        if "--helium" in sys.argv:
            if self.behaviour == "combined":
                return [_select("model", [*MODELS, "gemini-helium-low"], self.values["model"])]
            return [
                _select("model", [*MODELS, "gemini-helium"], self.values["model"]),
                _select("thought_level", LEVELS, self.values["thought_level"]),
            ]
        if self.behaviour == "levels":
            model = self.values["model"]
            found = [_select("model", list(BY_MODEL), model)]
            if levels := BY_MODEL[model]:
                found.append(_select("thought_level", levels, "high"))
            return found
        return [
            _select("model", MODELS, self.values["model"]),
            _select("thought_level", LEVELS, self.values["thought_level"]),
        ]

    async def initialize(self, protocol_version: int, **kwargs: Any) -> InitializeResponse:
        if self.behaviour == "image":
            return InitializeResponse.model_validate(
                {
                    "protocolVersion": protocol_version,
                    "agentCapabilities": {"promptCapabilities": {"image": True}},
                }
            )
        return InitializeResponse(protocol_version=protocol_version)

    async def new_session(self, cwd: str, **kwargs: Any) -> NewSessionResponse:
        self.cwd = cwd
        self.sessions += 1
        return NewSessionResponse(session_id=f"s{self.sessions}", config_options=self._options())

    async def set_config_option(
        self, config_id: str, session_id: str, value: Any, **kwargs: Any
    ) -> SetSessionConfigOptionResponse:
        offered = {o.id: [v.value for v in o.options] for o in self._options()}
        if value not in offered.get(config_id, []):
            raise acp.RequestError.invalid_params({"option": config_id, "value": str(value)})
        if self.behaviour == "other-model" and config_id == "thought_level":
            await self.conn.session_update(
                session_id=session_id,
                update=ConfigOptionUpdate(config_options=[_select("model", MODELS, MODELS[0])]),
            )
        if self.behaviour in {"notify", "drift"} and config_id == "thought_level":
            await self.conn.session_update(
                session_id=session_id, update=ConfigOptionUpdate(config_options=self._options())
            )
        if self.behaviour != "ignored" or config_id != "thought_level":
            self.values[config_id] = str(value)
        return SetSessionConfigOptionResponse(config_options=self._options())

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        self.cancelled.set()

    async def _say(self, text: str, message_id: str | None = None, session: str = "") -> None:
        await self.conn.session_update(
            session_id=session or self.session,
            update=AgentMessageChunk(
                session_update="agent_message_chunk",
                content=TextContentBlock(type="text", text=text),
                message_id=message_id,
            ),
        )

    async def _tool(self, kind: str, path: str | None, raw: dict[str, Any] | None = None) -> None:
        await self.conn.session_update(
            session_id=self.session,
            update=ToolCallStart(
                session_update="tool_call",
                tool_call_id="call_1",
                title=f"{kind} {path}",
                kind=kind,  # type: ignore[arg-type]
                status="in_progress",
                locations=[ToolCallLocation(path=path)] if path else None,
                raw_input=raw,
            ),
        )

    async def _until_cancelled(self) -> PromptResponse:
        await asyncio.wait_for(self.cancelled.wait(), 10)
        return PromptResponse(stop_reason="cancelled")

    async def prompt(self, prompt: list[Any], session_id: str, **kwargs: Any) -> PromptResponse:
        text = "".join(getattr(block, "text", "") for block in prompt)
        b = self.behaviour
        self.session, self.turns = session_id, self.turns + 1
        usage = Usage(
            total_tokens=175,
            input_tokens=100,
            cached_read_tokens=50,
            output_tokens=20,
            thought_tokens=5,
        )
        if self.marks and b in ("talk", "parity"):
            with (self.marks / "prompts.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps([os.getpid(), session_id, text]) + "\n")
            if b == "parity":
                answers = ["[1] Xin chào.", "[2] Mây.", "[99] Sai.", "[3] Mưa."]
                await self._say(answers[self.turns - 1])
            else:
                await self._say(f"[1] Câu trả lời {text.count('?')}.")
        elif b in ("echo", "levels", "combined"):
            secret_vars = sorted(k for k in os.environ if k.endswith("_API_KEY"))
            info = {"prompt": text, "cwd": self.cwd, "env": secret_vars, **self.values}
            await self._say(json.dumps(info, ensure_ascii=False))
        elif b == "image":
            await self._say(f"{prompt[1].mime_type}:{prompt[1].data}")
        elif b in {"notify", "drift", "other-model"}:
            if b == "drift":
                self.values["thought_level"] = "high"
            await self.conn.session_update(
                session_id=session_id, update=ConfigOptionUpdate(config_options=self._options())
            )
            await self._say("[1] Xin chào")
        elif b == "review-both":
            if "TASK: refine" in text:
                assert "[refine_unresolved]" in text
                await self._say("[1] Xin chào bạn.")
            else:
                assert "Soát lại cảnh: [1]" in text
                await self._say("? [1] Xem lại.")
        elif b == "editor-partial":
            if "[1] " not in text:
                raise acp.RequestError(429, "You have exhausted your quota; resets in 3h")
            await self._say("[1] Mưa rơi.\n? [2] Kiểm tra.")
        elif b == "editor-reject":
            await self._say("[1] <t1>Sai thẻ.</t1>")
        elif b == "editor":
            assert "TASK: refine" in text and "[1] Xin chào" in text
            assert "Giữ nguyên." not in text
            await self._say("[1] Chào bạn.\n[2] Không được sửa.")
        elif b == "ok":
            await self._say("Để tôi dịch cảnh này.", "m1")
            await self._tool("think", None)
            await self._say("[1] Xin ", "m2")
            await self._say("chào", "m2")
        elif b in ("late-tool", "idle-words", "idle-tool"):
            # A command that starts only after the answer, while nobody waits for anything.
            async def run_late() -> None:
                await asyncio.sleep(0.2)
                if b.startswith("idle-"):
                    for _ in range(3):
                        await self._say("[9] Stale")
                    if b == "idle-words":
                        return
                await self._tool("execute", None, {"command": "echo hi > ~/x"})

            self.later.append(asyncio.create_task(run_late()))
            await self._say("[1] Xin chào")
        elif b == "late-words":
            if self.turns > 1:  # the first conversation still talks during the second one
                await self._say("[9] Câu cũ. ", session="s1")
            await self._say(f"[1] Lượt {self.turns}")
        elif b == "recovers":
            if self.turns > 1:
                raise acp.RequestError(-32603, "Internal error")
            print("429 Too Many Requests, retrying", file=sys.stderr, flush=True)
            await self._say("[1] Xin chào")
        elif b == "inside":
            await self._tool("edit", str(Path(self.cwd) / "notes.md"))
            await self._say("[1] Xin chào")
        elif b in {"escape", "escape-raw", "execute"}:
            if b == "escape":
                await self._tool("edit", "/tmp/yf-outside.txt")
            elif b == "escape-raw":
                await self._tool("edit", None, {"TargetFile": "../outside.txt"})
            else:
                await self._tool("execute", None, {"command": "echo hi > ~/x"})
            return await self._until_cancelled()
        elif b == "permission":
            resp = await self.conn.request_permission(
                session_id=self.session,
                tool_call=ToolCallUpdate(
                    tool_call_id="call_2",
                    kind="edit",
                    locations=[ToolCallLocation(path="/etc/yf-outside")],
                ),
                options=[PermissionOption(option_id="ok", name="Allow", kind="allow_once")],
            )
            if resp.outcome.outcome == "selected" and self.marks:
                (self.marks / "was-allowed").write_text("x")
            return await self._until_cancelled()
        elif b == "child":
            # A command the agent started: it must die with the agent after a violation.
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            if self.marks:
                (self.marks / "child.pid").write_text(str(child.pid))
            await self._tool("edit", "/tmp/yf-outside.txt")
            return await self._until_cancelled()
        elif b in {"crash", "crash-quota", "crash-orphan"}:
            if b == "crash-quota":
                # Real agents log a lot before the line that matters.
                for i in range(40):
                    print(f"[info] step {i}: loading workspace index ...", file=sys.stderr)
                print("Error: You have exhausted your quota. Resets in 3h.", file=sys.stderr)
            if b == "crash-orphan":
                # A child that inherited our stdout keeps the pipe open after we die.
                subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            sys.stderr.flush()
            os._exit(3)
        elif b == "quota":
            raise acp.RequestError(429, "You have exhausted your quota; resets in 3h")
        elif b in {"notice-quota", "notice", "unmetered-answer"}:
            # A turn that ends normally although no model was asked: words, no usage.
            await self._say(
                {
                    "notice-quota": "You have exhausted your quota. Resets in 3h.",
                    "notice": "Something went sideways.",
                    "unmetered-answer": "[1] Hết quota rồi, try again in 3h!",
                }[b]
            )
            return PromptResponse(stop_reason="end_turn")
        elif b == "refusal":
            return PromptResponse(stop_reason="refusal")
        elif b in {"blocked", "blocked-midway", "quotes-filter"}:
            if self.marks:
                with (self.marks / "asked").open("a", encoding="utf-8") as out:
                    out.write("x")
            if b == "quotes-filter":  # a character reads such a message aloud
                await self._say(f"[1] Màn hình hiện:\n“{BLOCKED.strip()}”\n[2] Tôi tắt máy.")
            else:
                await self._say(("[1] Xin chào" if b == "blocked-midway" else "") + BLOCKED)
        elif b == "hang":
            await asyncio.sleep(60)
        return PromptResponse(stop_reason="end_turn", usage=usage)


async def main() -> None:
    marks = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    await acp.run_agent(FakeAgent(sys.argv[1], marks))  # type: ignore[arg-type]


if __name__ == "__main__":
    asyncio.run(main())
