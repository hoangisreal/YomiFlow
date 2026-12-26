"""Try a model for real: translate one fixed line through the Phase 2 prompt (one paid call).

Answers what a connection check cannot: does this model follow the answer format and keep the
markup tags, how long does a call take, and what does it cost (ADR-0014). The line is
invented (no book text) and carries an inline tag, like real EPUB italics.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from yomiflow.content.bible.model import Bible
from yomiflow.engines.lines import check_line
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.parse import parse_output
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking, Usage

PROBE_SOURCE = (
    "“You’re <t1>late</t1> again,” Mina said, tapping her watch. “The last train won’t wait.”"
)
# One line plus notes, with thinking on top; also caps what a runaway answer can cost.
PROBE_MAX_OUTPUT: dict[Thinking, int] = {"off": 400, "low": 2_000, "medium": 4_000, "high": 6_000}


@dataclass(frozen=True)
class ProbeResult:
    model: str
    ok: bool  # answered in the expected format with the tags intact
    text: str  # the translated line ("" when none could be read)
    problem: str  # why ``ok`` is False ("" when ok)
    latency_ms: int
    usage: Usage


def probe_request(model: str, thinking: Thinking = "off") -> LLMRequest:
    bible = Bible(series="Thử model")
    return LLMRequest(
        model=model,
        messages=(
            Message(role="system", content=prompt.system_prompt(bible)),
            Message(
                role="user",
                content=prompt.chapter_message(
                    title="Thử",
                    part=1,
                    parts=1,
                    source_lines=[(1, PROBE_SOURCE)],
                    bible=bible,
                    edges=[],
                    narrators=[],
                ),
            ),
            Message(role="assistant", content=prompt.ACK),
            Message(role="user", content=prompt.scene_request(1, [1], [])),
        ),
        thinking=thinking,
        max_output_tokens=PROBE_MAX_OUTPUT[thinking],
    )


def probe(runner: LLMRunner, model: str, thinking: Thinking = "off") -> ProbeResult:
    """One call; provider errors propagate (the caller words them), format problems do not."""
    started = time.monotonic()
    result = runner.complete(probe_request(model, thinking), purpose="probe")
    elapsed = result.latency_ms or int((time.monotonic() - started) * 1000)
    line = parse_output(result.text).get(1)
    if line is None:
        problem = "không đọc được dòng [1] trong câu trả lời"
        return ProbeResult(model, False, "", problem, elapsed, result.usage)
    problem = check_line(PROBE_SOURCE, line.text) or ""
    return ProbeResult(model, not problem, line.text, problem, elapsed, result.usage)
