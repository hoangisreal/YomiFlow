"""Does a live conversation of an agent already hold a request's history?

Codex and agy keep a conversation open and their vendors cache what is in it, so a request that
only adds one ask to a conversation costs a fraction of sending everything again. YomiFlow's
requests carry their whole history; this is how one is matched to an open conversation.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Sequence

from yomiflow.infra.llm.types import Message

_NOTES = re.compile(r"⟦[^⟧]*⟧")
_NOT_LETTERS = re.compile(r"[\W_]+")


def _said(answer: str) -> str:
    """The letters and digits of an answer. The engine replays the lines it stored, not the
    reply as it came: blank lines, a code fence or a note in another order are not a reason to
    pay for the whole chapter again, while a repaired word or tag is."""
    text = unicodedata.normalize("NFC", _NOTES.sub("", answer))
    return _NOT_LETTERS.sub("", text)


def held(setup: str, messages: Sequence[Message]) -> str:
    """Digest of a conversation: how it was set up (model, level) and everything said in it."""
    parts = [setup]
    for m in messages:
        parts += [m.role, _said(m.content) if m.role == "assistant" else m.content]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
