"""Replies for the offline ``echo`` provider: valid but untranslated output for every task.

Lets a user (and the end-to-end tests) run import → prescan → translate → export with no key.
"""

import json
import re

from yomiflow.engines.translate import prompt
from yomiflow.infra.llm.types import LLMRequest

_SOURCE_LINE = re.compile(r"^\[(\d+)\] (.*)$", re.MULTILINE)
_IDS = re.compile(r"\[(\d+)\]")


def echo_reply(request: LLMRequest) -> str:
    system = next((m.content for m in request.messages if m.role == "system"), "")
    task = system.splitlines()[0].strip() if system else ""
    if task == "TASK: cast":
        return json.dumps({"narrator": None, "characters": []})
    if task == "TASK: map":
        return json.dumps({})
    if task == "TASK: reduce":
        return json.dumps({"characters": [], "edges": [], "glossary": []})
    if task == "TASK: learn reference":  # align/learn.py LEARN_HEADER
        return json.dumps({"names": [], "terms": [], "address": []})
    if task == "TASK: suggest notebook changes":  # prescan/suggest.py SUGGEST_HEADER
        term = {"kind": "term", "op": "add", "source": "Dry Run", "target": "Chạy thử"}
        return json.dumps({"answer": "", "changes": [term]})
    if task == prompt.REFINE_HEADER:
        return "OK"
    if task != prompt.TRANSLATE_HEADER:
        return ""
    chapter = request.messages[1].content if len(request.messages) > 1 else ""
    source = {int(n): text for n, text in _SOURCE_LINE.findall(chapter)}
    last = request.messages[-1].content.splitlines()[0]
    wanted = [int(n) for n in _IDS.findall(last)]
    return "\n".join(f"[{n}] {source.get(n, '')}" for n in wanted)
