r"""Find which of many names / glossary terms occur in a text, in one pass.

QA and the notebook statistics used to run one regex per term over every line: 300 terms x
12,000 lines took 10-25 s and held the GIL, so every other API call waited too. A
:class:`TermMatcher` compiles all terms into one trie-shaped pattern and scans each text once,
with the same meaning as one ``(?<!\w)term(?!\w)`` case-blind search per term
(``qa.line_checks.term_pattern``): whole words, overlapping and nested terms all found.

Japanese has no spaces between words, so a term written in Japanese script ("水城" in
"水城リンが") is found anywhere in the text instead (ADR-0018).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from functools import lru_cache

from yomiflow.shared.source_lang import JA_SCRIPT, strip_ruby

_WORD = re.compile(r"\w")
type _Trie = dict[str, _Trie]


def _trie_pattern(words: Iterable[str]) -> str:
    """An alternation of ``words`` as a trie: branches split on the next character, and a word
    that ends where a longer one continues becomes an optional tail, tried longest first."""
    trie: _Trie = {}
    for word in words:
        node = trie
        for ch in word:
            node = node.setdefault(ch, {})
        node[""] = {}  # end of a word

    def build(node: _Trie) -> str:
        alts = [re.escape(ch) + build(child) for ch, child in sorted(node.items()) if ch]
        if not alts:
            return ""
        body = alts[0] if len(alts) == 1 else "(?:" + "|".join(alts) + ")"
        return f"(?:{body})?" if "" in node else body

    return build(trie)


def one_apostrophe(text: str) -> str:
    """Books print "Rin’s", models and people type "Rin's": compare names in one spelling."""
    return text.replace("’", "'")


@lru_cache(maxsize=1 << 16)  # a notebook taken over looks for each name in every entry
def term_key(name: str) -> str:
    """Two spellings of one term have the same key."""
    # Composed, as TermMatcher compares: "é" may be typed or stored as e + accent.
    return one_apostrophe(unicodedata.normalize("NFC", name.strip()).casefold())


class TermMatcher:
    """Which of ``terms`` (compared case-blind) a text contains as whole words."""

    def __init__(self, terms: Iterable[str]) -> None:
        # Composed (NFC) on both sides: an EPUB from macOS tools can hold "é" as e + accent.
        # Hits come back in the caller's own lower-case spelling, which its lookups key on.
        given = list(terms)
        terms = [one_apostrophe(unicodedata.normalize("NFC", t)) for t in given]
        self._yours: dict[str, set[str]] = {}
        for own, t in zip(given, terms, strict=True):
            self._yours.setdefault(t.lower(), set()).add(own.lower())
        # One spelling per term for the trie: lower-case, so terms differing only in case share
        # branches (the scan takes the longest term per branch), unless lower() changes the
        # length ("İ" becomes "i" + a combining dot): the case-blind regex would then miss it.
        self._spelled = {
            t.lower(): t.lower() if len(t.lower()) == len(t) else t
            for t in terms
            if t.strip() and not JA_SCRIPT.search(t)
        }
        self._japanese = frozenset(t.lower() for t in terms if t.strip() and JA_SCRIPT.search(t))
        self.terms = frozenset(self._spelled) | self._japanese
        self._pattern = (
            re.compile(
                rf"(?<!\w)(?=({_trie_pattern(self._spelled.values())})(?!\w))", re.IGNORECASE
            )
            if self.terms
            else None
        )
        # The scan reports the longest term starting at each position; shorter terms that
        # start there too are its prefixes ending before a non-word character.
        self._prefixes = {
            term: tuple(
                term[:i]
                for i in range(1, len(term))
                if not _WORD.match(term[i]) and term[:i] in self.terms
            )
            for term in self.terms
        }

    def found(self, text: str) -> set[str]:
        """The terms that occur in ``text``, lower-cased as they were given."""
        return {yours for hit in self._found(text) for yours in self._yours.get(hit, {hit})}

    def _found(self, text: str) -> set[str]:
        text = one_apostrophe(unicodedata.normalize("NFC", text))
        # Furigana marks (``｜水《みず》｜城《き》``) split a Japanese term: match the bare text.
        bare = strip_ruby(text.lower()) if self._japanese else ""
        hits = {t for t in self._japanese if t in bare}
        if self._pattern is None:
            return hits
        for m in self._pattern.finditer(text):
            term = m.group(1).lower()
            if term in self._prefixes:
                hits.add(term)
                hits.update(self._prefixes[term])
            else:  # a case pair lower() does not map (Kelvin sign, long s): check one by one
                hits.update(k for k, t in self._spelled.items() if _single(t).search(text))
        return hits


def _single(term: str) -> re.Pattern[str]:
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
