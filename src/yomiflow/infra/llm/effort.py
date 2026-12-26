"""What each vendor is really sent for the four effort levels, for its adapter and for the estimate.

"off" is where they differ: some models stop reasoning, others cannot and get their lowest level.
"""

from __future__ import annotations

import re

from yomiflow.infra.llm.anthropic import thinking_fields
from yomiflow.infra.llm.profiles import (
    DEEPSEEK_EFFORTS,
    PLAN_KINDS,
    ModelReasoning,
    ProviderProfile,
    nearest_effort,
)
from yomiflow.infra.llm.types import Thinking

# developers.openai.com and learn.microsoft.com, read 2026-12-26: GPT-5.1 and later 5.x take
# "none"; the o-series and the first GPT-5 always reason, at "medium" when nothing is said. The
# pages do not say what GPT-6 does without a level.
_OPENAI_CAN_STOP = re.compile(r"gpt-5\.\d")
_OPENAI_REASONS = re.compile(r"(?:o\d|gpt-[5-9])")
# These answer 400 to any level.
_OPENAI_PLAIN = re.compile(r"gpt-[34]|chatgpt-|gpt-\S*-chat")
# agy names some models with their level, and the name wins over the level picked.
LEVEL_SUFFIX = re.compile(r"^(.+)-(low|medium|high|xhigh)$")


def openai_effort(model: str, level: Thinking) -> str | None:
    """``reasoning_effort`` for a model of OpenAI; None: say nothing, it may not reason at all."""
    if _OPENAI_PLAIN.match(model):
        return None
    if level != "off":
        return level
    if _OPENAI_CAN_STOP.match(model):
        return "none"
    return "low" if _OPENAI_REASONS.match(model) else None


def openrouter_effort(info: ModelReasoning | None, level: Thinking) -> str | None:
    """The effort for a model on OpenRouter; None: switch its reasoning off.

    Mandatory reasoning (e.g. Gemini 3.8 Flash) rejects "enabled: false": low, as for every model
    that cannot stop. Unknown metadata also falls back to low rather than risking a 400."""
    if level == "off":
        if info is not None and not info.mandatory:
            return None
        level = "low"
    return info.effort(level) if info is not None else level


def level_sent(
    profile: ProviderProfile, model: str, level: Thinking, info: ModelReasoning | None = None
) -> Thinking:
    """The level ``model`` reasons at when the reader picks ``level``."""
    sent: str | None = None  # no field for it: the level changes nothing
    if profile.kind == "gemini":
        sent = "low" if level == "off" else level
    elif profile.kind == "anthropic":
        sent = thinking_fields(model, level).get("output_config", {}).get("effort")
    elif profile.kind in PLAN_KINDS:
        named = LEVEL_SUFFIX.match(model) if profile.kind == "acp" else None
        sent = named[2] if named else "low" if level == "off" else level
    elif profile.thinking == "deepseek":
        sent = None if level == "off" else nearest_effort(level, DEEPSEEK_EFFORTS)
    elif profile.thinking == "effort":
        sent = openai_effort(model, level)
    elif profile.thinking == "openrouter":
        sent = openrouter_effort(info, level)
    if sent is None or sent == "none":
        return "off"
    near = nearest_effort(sent, ("low", "medium", "high"))
    return "low" if near == "low" else "medium" if near == "medium" else "high"
