"""Offline providers: a scripted mock for tests and an echo provider for dry runs."""

from collections.abc import Callable, Iterable

from yomiflow.llm.errors import LLMError
from yomiflow.llm.types import LLMRequest, LLMResult, Usage


def _usage(request: LLMRequest, text: str) -> Usage:
    chars = sum(len(m.content) for m in request.messages)
    return Usage(
        input_tokens=chars // 4, cache_miss_tokens=chars // 4, output_tokens=len(text) // 4
    )


class MockProvider:
    """Returns scripted replies (or a responder's output) and records every request."""

    name = "mock"

    def __init__(
        self,
        replies: Iterable[str | LLMError] = (),
        *,
        responder: Callable[[LLMRequest], str] | None = None,
    ) -> None:
        self._replies = list(replies)
        self._responder = responder
        self.calls: list[LLMRequest] = []

    def complete(self, request: LLMRequest) -> LLMResult:
        self.calls.append(request)
        if self._replies:
            reply = self._replies.pop(0)
        elif self._responder is not None:
            reply = self._responder(request)
        else:
            raise AssertionError("MockProvider ran out of scripted replies")
        if isinstance(reply, LLMError):
            raise reply
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=reply,
            usage=_usage(request, reply),
            finish_reason="stop",
        )


class EchoProvider:
    """Dry-run provider: "translates" by echoing the source back, so the whole pipeline
    (placeholders, checkpoints, export) can be exercised without an API key or cost."""

    name = "echo"

    def complete(self, request: LLMRequest) -> LLMResult:
        # Imported lazily: the translate package depends on llm, not the other way round.
        from yomiflow.translate.dryrun import echo_reply

        text = echo_reply(request)
        return LLMResult(
            provider=self.name,
            model=request.model,
            text=text,
            usage=_usage(request, text),
            finish_reason="stop",
        )
