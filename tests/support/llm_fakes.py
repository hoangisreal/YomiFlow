"""Fake OpenAI and Gemini SDK clients and response builders for offline provider tests."""

from __future__ import annotations

import _thread
import threading
from collections.abc import Callable
from typing import Any

from google.genai import types as gtypes
from openai.types.chat import ChatCompletion

from yomiflow.infra.llm.errors import RateLimitError
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage

SAMPLE_REQ = LLMRequest(
    model="deepseek-flash",
    messages=(Message(role="user", content="Hello"),),
)


class InterruptedWait:
    """A vendor that answers ``good`` calls and then asks for a minute's wait each time. The user
    presses Ctrl-C during the first wait."""

    name = "busy"

    def __init__(self, reply: Callable[[LLMRequest], str], good: int) -> None:
        self.reply, self.good, self.calls = reply, good, 0
        self._lock = threading.Lock()

    def complete(self, request: LLMRequest) -> LLMResult:
        with self._lock:
            self.calls += 1
            nth = self.calls
        if nth <= self.good:
            return LLMResult(
                provider=self.name, model=request.model, text=self.reply(request), usage=Usage()
            )
        if nth == self.good + 1:
            threading.Timer(0.3, _thread.interrupt_main).start()
        raise RateLimitError("429", retry_after=60)


class FakeCompletions:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeOpenAI:
    def __init__(self, outcome: Any) -> None:
        self.completions = FakeCompletions(outcome)
        self.chat = self


def make_completion(finish: str = "stop", content: str | None = "Chào") -> ChatCompletion:
    return ChatCompletion.model_validate(
        {
            "id": "x",
            "object": "chat.completion",
            "created": 0,
            "model": "deepseek-flash",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": finish,
                    "message": {"role": "assistant", "content": content},
                }
            ],
            "usage": {
                "prompt_tokens": 100,
                "completion_tokens": 5,
                "total_tokens": 105,
                "prompt_cache_hit_tokens": 80,
                "prompt_cache_miss_tokens": 20,
            },
        }
    )


class FakeModels:
    def __init__(self, outcome: Any) -> None:
        self.outcome = outcome
        self.kwargs: dict[str, Any] = {}

    def generate_content(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


class FakeGenai:
    def __init__(self, outcome: Any) -> None:
        self.models = FakeModels(outcome)


def make_gemini_response(finish: str = "STOP") -> gtypes.GenerateContentResponse:
    return gtypes.GenerateContentResponse(
        candidates=[
            gtypes.Candidate(
                content=gtypes.Content(
                    role="model",
                    parts=[gtypes.Part(text="nghĩ...", thought=True), gtypes.Part(text="Chào")],
                ),
                finish_reason=gtypes.FinishReason(finish),
            )
        ],
        usage_metadata=gtypes.GenerateContentResponseUsageMetadata(
            prompt_token_count=100,
            cached_content_token_count=60,
            candidates_token_count=4,
            thoughts_token_count=7,
        ),
    )
