"""Notebook statistics: how many lines each entry occurs in, and names nested in other names.

Read-only over a volume's segments; the notebook UI shows the counts next to each entry so the
reviewer spends time on names the book actually uses (ADR-0014).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.bible.model import Bible
from yomiflow.content.bible.terms import spelling_key
from yomiflow.infra.store.repo import SegmentRow, TranslationRow

Kind = Literal["character", "term"]


@dataclass(frozen=True)
class EntryUsage:
    kind: Kind
    key: str  # character id or glossary source: send it back to list the lines
    label: str
    target: str  # Vietnamese name / term ("" = not set)
    hits: int  # lines whose English mentions the entry
    # Translated lines that mention it in English but lack the Vietnamese target; None when the
    # entry has no single target to look for (characters: aliases translate differently).
    missing: int | None


@dataclass(frozen=True)
class NestedName:
    inner: str  # the shorter name, found inside ``outer`` on word boundaries
    outer: str
    inner_entry: str  # "character:<id>" / "term:<source>"
    outer_entry: str


@lru_cache(maxsize=1024)
def _pattern(names: tuple[str, ...]) -> re.Pattern[str] | None:
    names = tuple(n for n in names if n.strip())
    if not names:
        return None
    # Longest first so "Kei Tanaka" is tried before "Kei"; any hit counts the line once.
    alts = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alts})(?!\w)", re.IGNORECASE)


def _entries(bible: Bible) -> list[tuple[Kind, str, str, str, tuple[str, ...]]]:
    out: list[tuple[Kind, str, str, str, tuple[str, ...]]] = [
        ("character", c.id, c.name, c.name_vi, tuple(c.names())) for c in bible.characters
    ]
    out += [("term", g.source, g.source, g.target, tuple(g.names())) for g in bible.glossary]
    return out


def _matches(names: tuple[str, ...], segments: Iterable[SegmentRow]) -> list[SegmentRow]:
    matcher = TermMatcher(names)  # as :func:`usage` counts them, Japanese names too
    return [s for s in segments if matcher.found(s.plain_text)]


def usage(
    bible: Bible, segments: Sequence[SegmentRow], translations: Mapping[int, TranslationRow]
) -> list[EntryUsage]:
    """One row per character and glossary entry, in notebook order.

    Every name of every entry goes into one matcher, so each line is scanned once (one regex
    per entry over the whole book took ~10 s for 380 entries)."""
    entries = _entries(bible)
    by_name: dict[str, list[int]] = {}
    for i, (_kind, _key, _label, _target, names) in enumerate(entries):
        for n in names:
            if n.strip():
                by_name.setdefault(n.lower(), []).append(i)
    matcher = TermMatcher(by_name)
    hits = [0] * len(entries)
    missing = [0] * len(entries)
    targets = [spelling_key(t) if k == "term" and t else "" for k, _key, _l, t, _n in entries]
    for s in segments:
        found = matcher.found(s.plain_text)
        if not found:
            continue
        tr = translations.get(s.id)
        vi_key = spelling_key(tr.text) if tr else ""
        for i in {i for name in found for i in by_name[name]}:
            hits[i] += 1
            if targets[i] and tr and targets[i] not in vi_key:
                missing[i] += 1
    return [
        EntryUsage(kind, key, label, target, hits[i], missing[i] if targets[i] else None)
        for i, (kind, key, label, target, _names) in enumerate(entries)
    ]


def lines_with(
    bible: Bible, kind: Kind, key: str, segments: Sequence[SegmentRow]
) -> list[SegmentRow] | None:
    """Segments mentioning one entry, in book order; None if the entry does not exist."""
    for k, entry_key, _label, _target, names in _entries(bible):
        if k == kind and entry_key == key:
            return _matches(names, segments)
    return None


def nested_names(bible: Bible) -> list[NestedName]:
    """Names of one entry that sit inside a name of a *different* entry.

    "Sun" (term) inside "Sun Festival" (term), or "Kei" (one character) inside "Kei Academy":
    the model and the glossary QA see the short one inside the long one, so the reviewer should
    check both targets agree. Aliases of the same character are not reported.
    """
    named: list[tuple[str, str]] = []
    for kind, key, _label, _target, names in _entries(bible):
        named += [(f"{kind}:{key}", n) for n in names if n.strip()]
    out: list[NestedName] = []
    seen: set[tuple[str, str]] = set()
    for inner_entry, inner in named:
        pat = _pattern((inner,))
        assert pat is not None
        for outer_entry, outer in named:
            if outer_entry == inner_entry or len(outer) <= len(inner):
                continue
            pair = (inner.lower(), outer.lower())
            if pair not in seen and pat.search(outer):
                seen.add(pair)
                out.append(NestedName(inner, outer, inner_entry, outer_entry))
    return out
