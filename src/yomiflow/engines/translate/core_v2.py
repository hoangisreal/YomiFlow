"""Opt-in native source index. A single immutable snapshot serves all chapter workers."""

from __future__ import annotations

import importlib
import re
import sqlite3
from collections import defaultdict
from functools import lru_cache
from types import ModuleType

from yomiflow.content.bible.match import TermMatcher, one_apostrophe
from yomiflow.content.bible.model import Bible, Edge, render_character_list, render_glossary_list
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.budget import estimate_source_tokens
from yomiflow.engines.translate.parse import ParsedLine, parse_output
from yomiflow.infra.llm.types import Message
from yomiflow.infra.store import repo
from yomiflow.shared.source_lang import JA_SCRIPT, strip_ruby

type Position = tuple[int, int, int]
VERSION = "core-v2.4"


def normalize_ids(text: str) -> str:
    # Strip only decoration around the ID. Never rewrite the translated body.
    return re.sub(r"(?m)^[ \t]*(?:[-*•][ \t]+)?\*\*(\[\d+\])\*\*(?=[ \t])", r"\1", text)


def native() -> ModuleType:
    return importlib.import_module("yf_context")


def available() -> bool:
    try:
        module = native()
    except ImportError, OSError:
        return False
    return all(
        hasattr(module, attr)
        for attr in ("Index", "Memory", "compile_context", "conflicts", "batches")
    ) and hasattr(module.Memory, "before")


def _names(values: list[str]) -> list[tuple[str, bool]]:
    return [(one_apostrophe(s.lower()), bool(JA_SCRIPT.search(s))) for s in values if s.strip()]


def _timeline(
    bible: Bible, evidence: dict[tuple[int, str], Position]
) -> list[tuple[Position, Edge]]:
    # A late revelation must not roll a newer rule back. Never propagate proposed
    # rules from a future volume, even if Phase 1 gave them no anchor.
    events: dict[Position, list[Edge]] = defaultdict(list)
    for edge in bible.edges:
        pos = edge.anchor_key()
        # Phase 1 records source quotes. A verbatim line is locatable; never guess
        # an offset from paraphrases or model-generated explanations.
        vol = edge.source_volume or (edge.anchor.volume if edge.anchor else 1)
        known = [evidence[(vol, q.strip())] for q in edge.evidence if (vol, q.strip()) in evidence]
        if known and not edge.settled():
            pos = max(pos, min(known))
        if edge.source_volume and not edge.settled():
            pos = max(pos, (edge.source_volume, 0, 0))
        events[pos].append(edge)
    active: dict[tuple[str, str], Edge] = {}
    result: list[tuple[Position, Edge]] = []
    for pos, edges in sorted(events.items()):
        changed: dict[tuple[str, str], Edge] = {}
        for edge in edges:
            prev = active.get(edge.pair())
            if prev and (prev.settled(), prev.anchor_key()) > (edge.settled(), edge.anchor_key()):
                continue
            active[edge.pair()] = changed[edge.pair()] = edge
        result.extend((pos, e) for e in changed.values())
    return result


class CorePlan:
    def __init__(self, conn: sqlite3.Connection, volume: repo.VolumeRow, bible: Bible) -> None:
        self.bible = bible
        self.volume = volume
        self.native = native()
        quotes = {q.strip() for e in bible.edges for q in e.evidence if q.strip()}
        evidence: dict[tuple[int, str], Position] = {}
        self.memory = self.native.Memory()
        self.weights: dict[int, int] = {}
        for book in repo.list_volumes(conn, series_id=volume.series_id):
            if book.ordinal > volume.ordinal or book.source_lang != volume.source_lang:
                continue
            chapters = {ch.id: ch.ordinal for ch in repo.list_chapters(conn, book.id)}
            lines = []
            for s in repo.list_segments(conn, volume_id=book.id):
                if book.id == volume.id:
                    self.weights[s.chapter_id] = self.weights.get(s.chapter_id, 0) + len(
                        s.source_text
                    )
                lines.append(((book.ordinal, chapters[s.chapter_id], s.ordinal), s.plain_text))
            lines.sort()
            for pos, line in lines:
                if line.strip() in quotes:
                    evidence.setdefault((pos[0], line.strip()), pos)
            self.memory.remember(lines)
        self.timeline = _timeline(bible, evidence)
        self.index = self.native.Index(
            [(c.id, _names(c.names())) for c in bible.characters],
            [_names(g.names()) for g in bible.glossary],
            [(e.pair(), pos) for pos, e in self.timeline],
        )

        # Bound each run's cache, not a global cache retaining the library.
        self._lookup = lru_cache(maxsize=64)(self.index.lookup)

    def cuts(self, chapter: int, segs: list[repo.SegmentRow]) -> set[int]:
        if len(segs) < 2:
            return set()
        start = (self.volume.ordinal, chapter, segs[0].ordinal)
        end = (*start[:2], segs[-1].ordinal)
        text = one_apostrophe(" ".join(s.plain_text for s in segs).lower())
        _, indices, _ = self._lookup(
            text, strip_ruby(text), self.bible.narrator_at(*start[:2]), start, end
        )
        return {self.timeline[i][0][2] for i in indices if self.timeline[i][0] > start}

    def window(self, ch: repo.ChapterRow, segs: list[repo.SegmentRow], cap: int) -> str:
        start = (self.volume.ordinal, ch.ordinal, segs[0].ordinal)
        text = " ".join(s.plain_text for s in segs)
        low = one_apostrophe(text.lower())
        pov = self.bible.narrator_at(*start[:2])
        cast, indices, terms = self._lookup(low, strip_ruby(low), pov, start, start)
        cast = set(cast)
        if pov:
            cast.add(pov)

        # Do not list every alias (e.g. a later identity). Keep the spellings
        # actually used so the model can resolve codes and glossary targets.
        def aliases(values: list[str]) -> list[str]:
            if not values:
                return []
            found = TermMatcher(values).found(text)
            return [v for v in values if v.lower() in found]

        # Undated descriptions, aliases, trigger prose and notes can reveal plot.
        chars = [
            c.model_copy(update={"descriptor": "", "aliases": aliases(c.aliases)})
            for c in self.bible.characters
            if c.id in cast
        ]
        glossary = [
            g.model_copy(update={"note": "", "aliases": aliases(g.aliases)})
            for i in terms
            if (g := self.bible.glossary[i]).says_something()
        ]
        edges = [
            self.timeline[i][1].model_copy(update={"trigger": "", "anchor": None}) for i in indices
        ]
        header = []
        if chars:
            header.append("Nhân vật:\n" + render_character_list(chars))
        if glossary:
            header.append("Thuật ngữ:\n" + render_glossary_list(glossary))
        lang = self.volume.source_lang
        evidence = self.memory.before(start, text, self.index, cast) if cast else []
        blocks = [
            ("Bối cảnh trước đó (không dịch): " + line, estimate_source_tokens(line, lang) + 14)
            for _, line in reversed(evidence)
        ]
        body = prompt.chapter_message(
            title=ch.title,
            part=1,
            parts=1,
            source_lines=[(s.ordinal, s.source_text) for s in segs],
            bible=self.bible,
            edges=edges,
            narrators=[],
            narrator=self.bible.by_id(pov) if pov else None,
            lang=lang,
        )
        room = max(0, min(500, cap - estimate_source_tokens(body + "".join(header), lang)))
        memory = self.native.compile_context(blocks, room)
        if memory:
            header.append(memory)
        return "\n\n".join([*header, body])

    def parse(self, reply: str, *, truncated: bool = False) -> dict[int, ParsedLine]:
        rows: list[tuple[int, str]] = []
        lines = parse_output(normalize_ids(reply), numbered=rows)
        # IDs outside any book's range cannot be sent to usize.
        bad = self.native.conflicts([(n, body) for n, body in rows if n <= 2**31 - 1])
        if truncated and rows:
            bad.add(rows[-1][0])
        return {n: line for n, line in lines.items() if n not in bad and n <= 2**31 - 1}


class ChapterSession:
    """A worker's previous AGY exchange, never shared across chapters."""

    def __init__(self, lang: str) -> None:
        self.lang = lang
        self.turns: list[Message] = []
        self.route: tuple[str, str, str] | None = None
        self.tokens = 0

    def prepare(
        self, system: str, body: str, ask: str, route: tuple[str, str, str], cap: int
    ) -> tuple[list[Message], str]:
        previous, self.turns = self.turns, []
        start = [Message(role="system", content=system)]
        if route[0] != "agy":
            return [
                *start,
                Message(role="user", content=body),
                Message(role="assistant", content=prompt.ACK),
            ], ask
        current = body + "\n\n" + ask
        if (
            route == self.route
            and previous
            and self.tokens + estimate_source_tokens(current, self.lang) <= cap
        ):
            return previous, current
        self.route = route
        self.tokens = 0
        return start, current

    def accept(self, prefix: list[Message], ask: str, answer: str) -> None:
        self.turns = [
            *prefix,
            Message(role="user", content=ask),
            Message(role="assistant", content=answer),
        ]
        self.tokens += estimate_source_tokens(ask, self.lang) + estimate_source_tokens(answer)
