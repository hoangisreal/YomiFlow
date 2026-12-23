"""Can a user's regular expression run for minutes on one line of a book?

``re`` has no time limit, so a slow pattern would hang a translation. The check reads the parsed
pattern and refuses the shapes that backtrack exponentially (a repeat inside a repeat, or
alternatives that start alike inside one) or by the cube of the line (repeats side by side that
match the same characters). It may refuse a harmless pattern; it runs nothing.
"""

from __future__ import annotations

import re._parser as re_parser  # type: ignore[import-not-found]  # stdlib pattern tree
from collections.abc import Callable, Sequence
from itertools import combinations
from typing import Any

type _Items = Sequence[tuple[Any, Any]]
type _Chars = frozenset[str]

_REPEATS = {re_parser.MAX_REPEAT, re_parser.MIN_REPEAT}
_LOOKAROUND = {re_parser.ASSERT, re_parser.ASSERT_NOT}
_SINGLE = {re_parser.LITERAL, re_parser.NOT_LITERAL, re_parser.ANY, re_parser.IN}
# One of each kind of character; with the pattern's own they tell whether two items overlap.
_PROBES = frozenset("aZáệ5_ \t\n.,!?“”’…-—")
# From this many different lengths on, a repeat counts as open-ended.
_LONG = 10
# Repeats side by side over the same characters: open-ended ones, and short ones (``a?a?a?…``,
# which double the work each).
_MAX_OPEN, _MAX_SHORT = 2, 12
_COPIES = 16  # of a fixed repeat; enough to pass both limits
_MAX_ITEMS = 4_000
_CATEGORIES: dict[str, Callable[[str], bool]] = {
    "CATEGORY_DIGIT": str.isdigit,
    "CATEGORY_SPACE": str.isspace,
    "CATEGORY_WORD": lambda c: c.isalnum() or c == "_",
}


def is_unsafe(source: str) -> bool:
    """True when the (valid) pattern may take exponential or cubic time."""
    probes = _PROBES | frozenset(source)
    return _Check(probes | {c.swapcase() for c in probes}).unsafe(list(re_parser.parse(source)))


class _Check:
    def __init__(self, probes: _Chars) -> None:
        self.probes = probes

    def unsafe(self, items: _Items, *, in_repeat: bool = False) -> bool:
        if self._neighbours_overlap(items):
            return True
        for op, av in items:
            if op in _REPEATS:
                low, high, body = av
                if in_repeat and low != high:
                    return True
                # ``(…)?`` comes at most once: what is inside does not repeat.
                if self.unsafe(body, in_repeat=in_repeat or (low != high and high > 1)):
                    return True
            elif op == re_parser.SUBPATTERN:
                if self.unsafe(av[3], in_repeat=in_repeat):
                    return True
            elif op == re_parser.BRANCH:
                if in_repeat and self._branches_alike(av[1]):
                    return True
                if any(self.unsafe(b, in_repeat=in_repeat) for b in av[1]):
                    return True
            elif op in _LOOKAROUND:
                if self.unsafe(av[1]):
                    return True
            elif op == re_parser.ATOMIC_GROUP:  # never entered again: only its inside counts
                if self.unsafe(av):
                    return True
            elif op == re_parser.POSSESSIVE_REPEAT:
                if self.unsafe(av[2]):
                    return True
            elif op == re_parser.GROUPREF and in_repeat:
                return True
        return False

    def _branches_alike(self, branches: Sequence[_Items]) -> bool:
        """Alternatives of a repeat that can read the same text in more than one way."""
        firsts = [self._first(b) for b in branches]
        return any(not b or _varies(b) for b in branches) or any(
            a & b for a, b in combinations(firsts, 2)
        )

    def _neighbours_overlap(self, items: _Items) -> bool:
        """``.*.*``, ``\\w*\\w*\\w*``, ``(a?){25}``: each splits the same text in many ways."""
        shared: _Chars | None = None
        open_ended = short = 0
        for chars, span in self._flat(items):
            if span == 0:  # something that must be there parts the repeats
                shared, open_ended, short = None, 0, 0
                continue
            if shared is None or not shared & chars:
                shared, open_ended, short = chars, 0, 0
            else:
                shared &= chars
            open_ended += span >= _LONG
            short += span < _LONG
            # Two are fine when they stay inside a word, not when both can run over the line.
            limit = _MAX_OPEN - 1 if {"a", " "} <= shared else _MAX_OPEN
            if open_ended > limit or short > _MAX_SHORT:
                return True
        return False

    def _flat(self, items: _Items) -> list[tuple[_Chars, int]]:
        """(characters, how many lengths it may take) of each item in a row; 0 = one that must
        match. Groups are opened, fixed repeats written out."""
        out: list[tuple[_Chars, int]] = []
        for op, av in items:
            if op in _REPEATS:
                low, high, body = av
                if low == high:
                    row = self._flat(body)
                    out += row * min(int(low), _COPIES) if len(row) < _MAX_ITEMS else row
                else:
                    span = _LONG if _varies(body) else min(int(high) - int(low), _LONG)
                    out.append((self._chars(body), span))
            elif op == re_parser.SUBPATTERN:
                out += self._flat(av[3])
            elif op != re_parser.AT and op not in _LOOKAROUND:  # those take no characters
                out.append((frozenset(), 0))
        return out

    def _chars(self, items: _Items) -> _Chars:
        """Every probe some item inside can match."""
        out: _Chars = frozenset()
        for op, av in items:
            if op in _SINGLE:
                out |= self._matches(op, av)
            elif op in _REPEATS or op == re_parser.POSSESSIVE_REPEAT:
                out |= self._chars(av[2])
            elif op == re_parser.SUBPATTERN:
                out |= self._chars(av[3])
            elif op == re_parser.BRANCH:
                out = out.union(*(self._chars(b) for b in av[1]))
            elif op == re_parser.ATOMIC_GROUP:
                out |= self._chars(av)
        return out

    def _first(self, items: _Items) -> _Chars:
        """Every probe a match may start with."""
        out: _Chars = frozenset()
        for op, av in items:
            if op in _SINGLE:
                return out | self._matches(op, av)
            if op in _REPEATS or op == re_parser.POSSESSIVE_REPEAT:
                out |= self._first(av[2])
                if av[0] > 0:
                    return out
            elif op == re_parser.SUBPATTERN:
                return out | self._first(av[3])
            elif op == re_parser.BRANCH:
                return out.union(*(self._first(b) for b in av[1]))
            elif op == re_parser.ATOMIC_GROUP:
                return out | self._first(av)
        return out

    def _matches(self, op: Any, av: Any) -> _Chars:
        if op == re_parser.ANY:
            return self.probes
        if op == re_parser.LITERAL:
            # Either case: the rule may ignore it.
            return frozenset(c for c in self.probes if c.casefold() == chr(av).casefold())
        if op == re_parser.NOT_LITERAL:
            return self.probes - {chr(av)}
        members: set[str] = set()
        negated = False
        for kind, value in av:
            if kind == re_parser.NEGATE:
                negated = True
            elif kind == re_parser.LITERAL:
                members |= self._matches(re_parser.LITERAL, value)
            elif kind == re_parser.RANGE:
                members |= {c for c in self.probes if value[0] <= ord(c) <= value[1]}
            else:
                name = str(value).replace("_NOT_", "_")
                inside = {c for c in self.probes if _CATEGORIES[name](c)}
                members |= self.probes - inside if "_NOT_" in str(value) else inside
        return self.probes - members if negated else frozenset(members)


def _varies(items: _Items) -> bool:
    """True when the items hold a repeat of more than one length."""
    for op, av in items:
        if op in _REPEATS and (av[0] != av[1] or _varies(av[2])):
            return True
        if op == re_parser.SUBPATTERN and _varies(av[3]):
            return True
        if op == re_parser.BRANCH and any(_varies(b) for b in av[1]):
            return True
    return False
