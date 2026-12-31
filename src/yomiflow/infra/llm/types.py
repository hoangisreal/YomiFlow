"""Provider-neutral request/response models shared by every adapter."""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["system", "user", "assistant"]
# The four levels a user picks from. Vendors have more names and different ones: each adapter maps
# these to what its model takes. "off" on a model that always reasons is "low".
Thinking = Literal["off", "low", "medium", "high"]


class Message(BaseModel):
    model_config = ConfigDict(frozen=True)
    role: Role
    content: str


class LLMRequest(BaseModel):
    model_config = ConfigDict(frozen=True)
    model: str
    messages: tuple[Message, ...]
    thinking: Thinking = "off"
    max_output_tokens: int | None = None
    temperature: float | None = None
    json_mode: bool = False
    image: tuple[str, bytes] | None = None


def cache_points(messages: Sequence[Message]) -> set[int]:
    """Messages after which a vendor with explicit prompt caching should store what it read.

    The system prompt serves the whole volume, the chapter (first user message of a session)
    all its scenes, and the last ask the next scene, which resends everything before it. Four
    is the most Anthropic takes.
    """
    points = {i for i, m in enumerate(messages) if m.role == "system"}
    talk = [i for i, m in enumerate(messages) if m.role != "system"]
    if len(talk) >= 3 and messages[talk[0]].role == "user":
        points |= {talk[0], talk[-1]}
    return points


class Usage(BaseModel):
    model_config = ConfigDict(frozen=True)
    input_tokens: int = 0
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    # Actual USD billed by the provider when returned in the API response (e.g. OpenRouter).
    cost_usd: float | None = None


class LLMResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    provider: str
    model: str
    text: str
    usage: Usage
    finish_reason: str | None = None
    latency_ms: int = 0
