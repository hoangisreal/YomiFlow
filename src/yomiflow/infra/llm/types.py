"""Provider-neutral request/response models shared by every adapter."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["system", "user", "assistant"]
Thinking = Literal["off", "low", "high"]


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
