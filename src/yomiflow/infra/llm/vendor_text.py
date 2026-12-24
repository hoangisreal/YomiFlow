"""What a vendor said about a failed request, made safe to show, store and log.

"HTTP 403: no permission" sends the user guessing; the vendor's own sentence ("Key limit
exceeded", "this model needs a verified organization") names the fix. Its body can also echo
part of the API key, an account id or the request (the book's text), so only the message is
read, anything key-like is masked and the length is capped.
"""

from __future__ import annotations

import json
import re

from yomiflow.infra.llm.keys import redact

MAX_CHARS = 240
MASKED_CHARS = 2_000

_MASK = "***"
_KEYISH = re.compile(
    r"""(?xi)
    \bbearer\s+\S+
    | (?<![\w-]) (?:sk|rk|pk)[-_][\w*.-]+                                  # OpenAI, Anthropic, ...
    | (?<![\w-]) (?:gsk|xai|hf|fw|key|org|proj|user)[-_](?=[\w*.-]*[\d*])[\w*.-]+
    | \bAIza[\w-]+                                                        # Google
    | [\w-]*\*{2,}[\w*-]*                                                 # "****abcd"
    | (?<![\w-]) (?=[a-z]*\d)[a-z\d]{24,} (?![\w-])                       # a long opaque token
    | [\w.+-]+@[\w-]+(?:\.[\w-]+)+                                        # an e-mail address
    """
)


def mask(text: str) -> str:
    """The start of ``text`` without known keys and without anything that looks like one."""
    # Cut before the pattern runs: it takes quadratic time on one long unbroken run of letters
    # (12 s for 32,000), and nothing longer is ever shown or stored.
    return _KEYISH.sub(_MASK, redact(text)[:MASKED_CHARS])


def vendor_message(body: object) -> str:
    """The vendor's sentence from an error body (parsed JSON, text or bytes); "" when there is
    none worth showing, such as a proxy's HTML page."""
    text = " ".join(mask(_message(body)).split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS].rstrip() + "…"


def _message(body: object, depth: int = 0) -> str:
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        text = body.strip()
        if text[:1] in ("{", "["):
            try:
                return _message(json.loads(text), depth + 1) if depth < 4 else ""
            except ValueError:
                return ""  # cut-off JSON: its pieces may hold the request
        return "" if text.startswith("<") else text
    if isinstance(body, list):  # Gemini wraps the object in a list
        return _message(body[0], depth + 1) if body and depth < 4 else ""
    if not isinstance(body, dict) or depth >= 4:
        return ""
    error = body.get("error", body)
    if not isinstance(error, dict):
        return _message(error, depth + 1)
    message = error.get("message")
    said = message if isinstance(message, str) else ""
    # A gateway (OpenRouter) says only "Provider returned error" and keeps the real one in raw.
    meta = error.get("metadata")
    inner = _message(meta.get("raw"), depth + 1) if isinstance(meta, dict) else ""
    return f"{said}: {inner}" if said and inner else said or inner
