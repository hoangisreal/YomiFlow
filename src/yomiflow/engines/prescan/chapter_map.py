"""One chapter's text for the map call, and its facts checked against that text."""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from yomiflow.engines.prescan.prompts import (
    MAP_MAX_CHARS,
    MAP_MAX_OUTPUT,
    MAP_MAX_OUTPUT_REASONING,
    MAP_SYSTEM,
)
from yomiflow.engines.prescan.schema import ChapterFacts, Interaction
from yomiflow.infra.llm.errors import (
    TruncatedError,
)
from yomiflow.infra.llm.jsonout import ask_json
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo
from yomiflow.shared.source_lang import strip_ruby

logger = logging.getLogger(__name__)


def merge_facts(parts: list[ChapterFacts]) -> ChapterFacts:
    """Facts of a chapter mapped in pieces: lists concatenated, presence de-duplicated."""
    present = list(dict.fromkeys(n for p in parts for n in p.present))
    return ChapterFacts(
        present=present,
        narrator=next((p.narrator for p in parts if p.narrator), None),
        interactions=[i for p in parts for i in p.interactions],
        changes=[c for p in parts for c in p.changes],
        terms=[t for p in parts for t in p.terms],
        facts=[f for p in parts for f in p.facts],
    )


@dataclass
class OutputRoom:
    """How many output tokens a map call may take; raised once a model spent them thinking."""

    tokens: int = MAP_MAX_OUTPUT


def map_text(
    runner: LLMRunner,
    model: str,
    cast_text: str,
    heading: str,
    text: str,
    depth: int = 0,
    system: str = MAP_SYSTEM,
    room: OutputRoom | None = None,
) -> ChapterFacts:
    """Map one chapter; if the reply is cut off, map each half and merge (up to 4 pieces).

    Dialogue-heavy chapters can make the model list far more facts than asked for; splitting
    keeps each reply under the output cap instead of failing the whole prescan.

    A reply cut off by the model's own reasoning is asked for once more with a higher cap:
    half a chapter makes the model think just as long. ``room`` carries that cap from one
    chapter of the run to the next.
    """
    room = room or OutputRoom()
    given = room.tokens
    try:
        return ask_json(
            runner,
            model=model,
            system=system,
            user=f"# Cast\n{cast_text}\n\n# {heading}\n{text}",
            schema=ChapterFacts,
            purpose="prescan.map",
            # The vendor default (~4k tokens) truncates long chapters' fact lists.
            max_output_tokens=given,
        )
    except TruncatedError as exc:
        thought = exc.usage is not None and 2 * exc.usage.reasoning_tokens > exc.usage.output_tokens
        if thought and given < MAP_MAX_OUTPUT_REASONING:
            logger.warning(
                "%s: model nghĩ quá dài nên bị cắt, đọc lại với hạn mức cao hơn", heading
            )
            room.tokens = MAP_MAX_OUTPUT_REASONING
            return map_text(runner, model, cast_text, heading, text, depth, system, room)
        lines = text.splitlines()
        if depth >= 2 or len(lines) < 2:
            raise
        logger.warning("%s: câu trả lời bị cắt ngang, đọc lại thành hai nửa", heading)
        mid = len(lines) // 2
        halves = ("\n".join(lines[:mid]), "\n".join(lines[mid:]))
        return merge_facts(
            [
                map_text(
                    runner,
                    model,
                    cast_text,
                    f"{heading} (part {n})",
                    half,
                    depth + 1,
                    system,
                    room,
                )
                for n, half in enumerate(halves, start=1)
            ]
        )


def chapter_scenes(conn: sqlite3.Connection, chapter_id: int) -> list[list[str]]:
    """The chapter's numbered lines, grouped by scene (consecutive segments of one scene)."""
    scenes: list[list[str]] = []
    last: int | None = None
    for seg in repo.list_segments(conn, chapter_id=chapter_id):
        if not scenes or seg.scene_id != last:
            scenes.append([])
            last = seg.scene_id
        scenes[-1].append(f"[{seg.ordinal}] {seg.plain_text}")
    return scenes


def _pack(items: Sequence[str], limit: int) -> list[list[str]]:
    """Greedy groups of ``items`` whose joined length stays within ``limit``.

    An item longer than ``limit`` gets a group of its own: it is never cut or dropped.
    """
    groups: list[list[str]] = []
    size = 0
    for item in items:
        n = len(item) + 1  # + the joining newline
        if not groups or size + n > limit:
            groups.append([])
            size = 0
        groups[-1].append(item)
        size += n
    return groups


def split_for_map(scenes: Sequence[Sequence[str]], limit: int = MAP_MAX_CHARS) -> list[str]:
    """Cut a chapter into map units of at most ``limit`` chars, keeping every line.

    Units hold whole scenes where possible; only a scene longer than ``limit`` is cut, between
    paragraphs. EPUBs that pack several chapters into one spine file can exceed the limit, and
    cutting them off would keep the later characters and their address out of the bible.
    """
    chunks = ["\n".join(g) for scene in scenes for g in _pack(scene, limit)]
    return ["\n".join(g) for g in _pack(chunks, limit)] or [""]


def sample_text(texts: list[str], max_chars: int) -> str:
    """Take evenly balanced head/middle/tail slices when a volume exceeds ``max_chars``."""
    total = sum(len(t) for t in texts)
    if total <= max_chars:
        return "\n\n".join(texts)
    ratio = max_chars / total
    parts: list[str] = []
    for t in texts:
        budget = max(200, int(len(t) * ratio))
        if len(t) <= budget:
            parts.append(t)
        elif budget < 600:
            parts.append(t[:budget] + " […]")
        else:
            head = budget // 2
            tail = budget // 4
            mid = budget - head - tail
            mid_start = max(head, (len(t) - mid) // 2)
            parts.append(f"{t[:head]} […] {t[mid_start : mid_start + mid]} […] {t[-tail:]}")
    return "\n\n".join(parts)


QUOTED = re.compile(
    r"[\'\u2018\u2019\"\u201c\u201d]([^\'\u2018\u2019\"\u201c\u201d]+)[\'\u2018\u2019\"\u201c\u201d]"
)


_NORM_QUOTE = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2014": "-",
        "\u2013": "-",
        "\u2026": "...",
    }
)
MIN_VERIFIED_QUOTE_CHARS = 16


def _norm_evidence(text: str) -> str:
    return " ".join(text.translate(_NORM_QUOTE).casefold().split())


def verify_chapter_facts(facts: ChapterFacts, text: str, *, ja: bool = False) -> ChapterFacts:
    """Drop map interactions whose quoted evidence does not exist in ``text`` (Trucheman pattern).

    Prevents hallucinated dialogue quotes from fast map models from poisoning the reduce step
    with invented address relationships. Short or omitted quotes are kept as-is.
    """
    if not facts.interactions or not text:
        return facts
    haystack = _norm_evidence(strip_ruby(text) if ja else text)
    strip_chars = "\"' .「」『』。" if ja else "\"' ."
    kept: list[Interaction] = []
    dropped = 0
    for it in facts.interactions:
        raw_q = strip_ruby(it.quote) if ja else it.quote
        q = _norm_evidence(raw_q).strip(strip_chars)
        if len(q) < MIN_VERIFIED_QUOTE_CHARS:
            kept.append(it)
            continue
        if "..." in q:
            pieces = [
                p.strip(strip_chars) for p in q.split("...") if len(p.strip(strip_chars)) >= 8
            ]
            found = bool(pieces) and all(p in haystack for p in pieces)
        else:
            found = q in haystack
        if found:
            kept.append(it)
        else:
            dropped += 1
    if not dropped:
        return facts
    logger.info("prescan: dropped %d interaction(s) with ungrounded quote", dropped)
    return facts.model_copy(update={"interactions": kept})
