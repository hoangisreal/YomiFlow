"""Ask for JSON, validate it with pydantic, and retry once with the validation error."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable

from pydantic import BaseModel, ValidationError

from yomiflow.infra.llm.errors import FailedCall, ProviderError
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Message, Thinking
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


class BadJSONError(ProviderError):
    """The model kept returning output that does not validate."""


def extract_json(text: str) -> str:
    text = _FENCE.sub("", text.strip())
    start = min((i for i in (text.find("{"), text.find("[")) if i >= 0), default=-1)
    if start < 0:
        return text
    end = max(text.rfind("}"), text.rfind("]"))
    return text[start : end + 1] if end > start else text[start:]


def _problem(exc: ValueError) -> str:
    """What is wrong with the reply, for the log: pydantic's own text quotes the reply, which
    can hold the book's text."""
    if isinstance(exc, ValidationError):
        parts = [
            f"{'.'.join(map(str, e['loc'])) or '(gốc)'}: {e['msg']}"
            for e in exc.errors(include_url=False, include_context=False, include_input=False)
        ]
        return "; ".join(parts)[:300]
    return str(exc)[:300]


def _trim_echo(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = max(1, limit // 2)
    omitted = len(text) - 2 * half
    return f"{text[:half]}\n…({omitted} chars omitted)…\n{text[-half:]}"


def ask_json[T: BaseModel](
    runner: LLMRunner,
    *,
    model: str,
    system: str,
    user: str,
    schema: type[T],
    purpose: str,
    thinking: Thinking = "off",
    max_output_tokens: int | None = None,
    repairs: int = 1,
    max_echo_chars: int = 800,
    check: Callable[[T], None] | None = None,
) -> T:
    """``check`` raises ``ValueError`` (its text goes back to the model) for a reply that fits
    the schema but cannot be right; it is retried like one that does not fit."""
    messages = [Message(role="system", content=system), Message(role="user", content=user)]
    for attempt in range(repairs + 1):
        result = runner.complete(
            LLMRequest(
                model=model,
                messages=tuple(messages),
                thinking=thinking,
                json_mode=True,
                max_output_tokens=max_output_tokens,
                temperature=0.2,
            ),
            purpose=purpose,
        )
        try:
            reply = schema.model_validate(json.loads(extract_json(result.text)))
            if check is not None:
                check(reply)
            return reply
        except ValueError as exc:  # JSONDecodeError, ValidationError, check
            problem = _problem(exc)
            logger.warning(
                "%s:%s %s: JSON không hợp lệ (lần %d): %s",
                runner.provider.name,
                model,
                purpose,
                attempt + 1,
                problem,
            )
            runner.keep_bad_reply(purpose, model, problem, result.text)
            messages += [
                Message(role="assistant", content=_trim_echo(result.text, max_echo_chars)),
                Message(
                    role="user",
                    content=f"Output was not valid for the schema: {str(exc)[:1500]}\n"
                    "Return the corrected JSON only.",
                ),
            ]
    err = BadJSONError(f"{purpose}: không nhận được JSON hợp lệ sau {repairs + 1} lần thử")
    step = runner.purpose_prefix + purpose
    err.call = FailedCall(runner.provider.name, model, step, repairs + 1)
    raise coded(err, "llm_bad_json", model=model, tries=repairs + 1)
