"""Vietnamese titles for the table of contents of an exported book."""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import etree

from yomiflow.content.epub.bilingual import semantic_kinds
from yomiflow.content.epub.book import EpubBook, resolve_href
from yomiflow.content.epub.markup import NS, XHTML, text_of
from yomiflow.content.segment.placeholder import (
    Skeleton,
    local_name,
    unescape,
)

# A TOC label may match a short translated paragraph (a styled title) by exact text.
TOC_TITLE_MAX = 80
# Lists whose entries name something else than the chapter they point into: a page number, a
# picture, "Start reading".
_OTHER_LISTS = {"page-list", "doc-pagelist", "landmarks", "loi", "lot", "loa", "lov"}


_TAGS = re.compile(r"<\s*/?\s*t(\d+)\s*/?\s*>")


def plain(text: str, skeleton: Skeleton) -> str:
    """Placeholder text as a one-line label: a line break reads as a space, any other tag as
    nothing (a drop cap or a note reference must not open a gap inside a word)."""

    def gap(m: re.Match[str]) -> str:
        tok = skeleton.tokens.get(int(m.group(1)))
        return " " if tok is not None and local_name(tok.template) == "br" else ""

    return unescape(" ".join(_TAGS.sub(gap, text).split()))


def fold(text: str) -> str:
    """Letters and digits only: a TOC label and its headings differ in punctuation and case."""
    return "".join(c for c in text.casefold() if c.isalnum())


@dataclass(slots=True)
class Title:
    """A heading, or a short paragraph that may be a styled chapter title."""

    folded: str
    vi: str | None = None  # None: left in English


def _joined_title(label: str, titles: list[Title], start: int) -> str | None:
    """Vietnamese for a label made of consecutive titles ("Chapter 1: The Start" over an h1 and
    an h2), or None. The run at or after ``start`` (the heading the entry points to) wins; one
    part still in English keeps the whole label as it is, rather than half of it."""
    want = fold(label)
    if start < len(titles) and titles[start].folded == want:
        return None  # one heading is the whole label
    for i in [*range(start, len(titles)), *range(start)]:
        got = ""
        for j in range(i, len(titles)):
            piece = titles[j].folded
            if not piece or not want.startswith(piece, len(got)):
                break
            got += piece
            if got == want and j > i:
                return _join(label, titles[i : j + 1])
    return None


# What a label puts between two titles; any other mark there (a quote) belongs to a title.
_TITLE_SEPARATORS = frozenset(":-–—―.,·・|/")  # noqa: RUF001


def _join(label: str, parts: list[Title]) -> str:
    """The parts' translations with the separators ``label`` has between their sources."""
    out = ""
    pos = 0
    for part in parts:
        if part.vi is None:
            return label
        begin = pos
        while not fold(label[pos]):
            pos += 1
        if out:
            gap = "".join(c for c in label[begin:pos] if c.isspace() or c in _TITLE_SEPARATORS)
            mark = gap.strip()
            out += gap if mark and not out.endswith(mark) else " "
        out += part.vi
        left = len(part.folded)
        while left > 0:  # past this part's letters in the label
            left -= len(fold(label[pos]))
            pos += 1
    return " ".join(out.split())


def ids_around(el: etree._Element) -> list[str]:
    """Fragments that lead to a heading: its own id, its ancestors' and its descendants'."""
    found = [a.get("id") for a in [el, *el.iterancestors(), *el.iterdescendants()]]
    return [f for f in found if f]


def translate_toc(
    book: EpubBook,
    anchors: dict[tuple[str, str], str | None],
    labels: dict[str, str],
    runs: dict[str, list[Title]],
    starts: dict[tuple[str, str], int],
) -> None:
    """Rename nav/NCX entries by the heading(s) they point to; matching text is the fallback."""
    if not anchors and not labels:
        return

    renamed: dict[tuple[tuple[str, str], str], str] = {}  # contents entries: target and label

    def vi_for(base: str, href: str, label: str, *, other: bool = False) -> str | None:
        target = (book.entry_name(resolve_href(base, href)), href.partition("#")[2])
        label = " ".join(label.split())
        vi = _joined_title(label, runs.get(target[0], []), starts.get(target, 0))
        # Another list follows the contents where both say the same.
        vi = vi or (renamed.get((target, label)) if other else anchors.get(target))
        vi = vi or labels.get(label)  # None: text match
        if vi and not other:
            renamed[target, label] = vi
        return vi

    for item in book.manifest.values():
        if "nav" in item.properties and book.has(item.path):
            if (tree := book.side_document(item.path)) is None:
                continue
            links = [
                (any(semantic_kinds(n) & _OTHER_LISTS for n in a.iterancestors()), a)
                for a in tree.iter(f"{XHTML}a")
            ]
            for other, a in sorted(links, key=lambda link: link[0]):  # the contents first
                vi = vi_for(item.path, a.get("href") or "", text_of(a), other=other)
                if vi:
                    for child in list(a):
                        a.remove(child)
                    a.text = vi
        elif item.media_type == "application/x-dtbncx+xml" and book.has(item.path):
            if (tree := book.side_document(item.path)) is None:
                continue
            for point in tree.iter(f"{{{NS['ncx']}}}navPoint"):
                text_el = point.find("ncx:navLabel/ncx:text", NS)
                content = point.find("ncx:content", NS)
                if text_el is None or content is None:
                    continue
                vi = vi_for(item.path, content.get("src") or "", text_el.text or "")
                if vi:
                    text_el.text = vi
