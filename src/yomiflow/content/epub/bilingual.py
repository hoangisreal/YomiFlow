"""Bilingual export: each translated body paragraph is preceded by its English original.

Readers use it to check a translation on their e-reader and learners to read both languages
(the layout of bilingual_book_maker). It stays an edit of the original DOM (ADR-0001): the
translated block is the book's own element, and the English copy is a snapshot of that same
element taken before the translation was applied, so classes, inline formatting, ruby and links
survive in both. Only one of the two may carry ``id``s, or links, the TOC and footnote back
references would point at two elements; the English copy keeps them because it comes first, so
a link lands at the start of the pair.
"""

from __future__ import annotations

import copy
import posixpath
from collections import defaultdict
from collections.abc import Container
from urllib.parse import quote, unquote

from lxml import etree

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.markup import NS, XHTML, XML_LANG

SRC_CLASS = "yf-src"
SRC_GAP = "0.6em"  # above each pair; `style.py` keeps it when a paragraph gap is chosen
CSS_PATH = "yomiflow-bilingual.css"  # next to the OPF
CSS_ID = "yomiflow-bilingual-css"
# Smaller and grey rather than translucent: e-ink screens render opacity poorly, #555 stays
# readable there and in night modes that invert colours. ``body .yf-src`` outranks a plain
# ``p.calibre`` and the link comes last in <head>, so the publisher's paragraph style does not
# undo it while indents and fonts still come from the book.
BILINGUAL_CSS = f"""/* YomiFlow bilingual export: the English original above each paragraph */
body .yf-src {{
  font-size: 0.85em;
  color: #555555;
  margin-top: {SRC_GAP};
}}
"""

# Only prose blocks are doubled; list items and table cells would gain a bullet or a column.
_PAIRED = frozenset({"p", "div", "blockquote"})
_MEDIA = frozenset({"img", "svg", "picture", "object", "video", "audio"})
# Titles, captions and notes stay in one language (Vietnamese): a note popup would otherwise
# show only the English half, and a title is not prose to compare.
_SINGLE_TYPES = frozenset(
    {
        "footnote",
        "endnote",
        "rearnote",
        "note",
        "title",
        "subtitle",
        "bridgehead",
        "pagebreak",
        "toc",
        "doc-footnote",
        "doc-endnote",
        "doc-subtitle",
        "doc-pagebreak",
        "doc-toc",
    }
)
_ANCESTOR_TYPES = _SINGLE_TYPES - {"pagebreak", "doc-pagebreak"}
_SINGLE_ANCESTORS = frozenset({"figure", "nav", "hgroup", "header", "caption", "figcaption"})
EPUB_TYPE = f"{{{NS['epub']}}}type"
XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _name(el: etree._Element) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def pair_block(el: etree._Element, toc_ids: Container[str]) -> etree._Element | None:
    """The block to show in both languages for a text segment's element, or None (one language).

    A paragraph cut into sentence runs (unattributed spans, PIPELINE_VERSION 7) is paired as a
    whole: the runs share one ``<p>``. A loose-text span beside blocks has no block of its own
    and stays single. ``toc_ids`` are this document's fragments the TOC points to: such a block
    is a chapter title styled as a paragraph.
    """
    if _name(el) == "span":
        parent = el.getparent()
        if parent is None or any(_name(c) != "span" for c in parent if isinstance(c.tag, str)):
            return None
        el = parent
        # The runs may sit inside the one inline element that wraps the paragraph's whole text
        # (<p><i>…</i></p>, PIPELINE_VERSION 10): the pair is still the paragraph.
        while (
            _name(el) not in _PAIRED
            and (up := el.getparent()) is not None
            and len(up) == 1
            and not (up.text or "").strip()
            and not (el.tail or "").strip()
        ):
            el = up
    if _name(el) not in _PAIRED:
        return None
    if semantic_kinds(el) & _SINGLE_TYPES:
        return None
    for node in el.iterancestors():
        # Inside a note <aside>, figure, header or title group the paragraph stays single
        # (matches ADR-0007 and <p epub:type="footnote">).
        if _name(node) in _SINGLE_ANCESTORS or semantic_kinds(node) & _ANCESTOR_TYPES:
            return None
    if any(i in toc_ids for i in _ids(el)):
        return None
    return el


def semantic_kinds(el: etree._Element) -> set[str]:
    """What the book says an element is, by ``epub:type`` or ARIA role."""
    return set((el.get(EPUB_TYPE) or "").split()) | set((el.get("role") or "").split())


def _ids(el: etree._Element) -> list[str]:
    return [
        i
        for d in el.iter()
        if isinstance(d.tag, str)
        for attr in ("id", XML_ID)
        for i in (d.get(attr),)
        if i
    ]


def add_source_copies(
    book: EpubBook,
    pairs: list[tuple[str, etree._Element, etree._Element]],
    *,
    source_lang: str,
) -> int:
    """Insert each English snapshot right before its translated block; returns the pair count.

    ``pairs`` holds (document path, translated block in the book, English deep copy taken before
    translating). Ids move to the English copy (see the module docstring); the copy is marked
    ``yf-src`` and tagged with the source language, so readers hyphenate and speak it as
    English inside a ``vi`` book. Run after :meth:`EpubBook.set_language`, which would turn the
    copy's ``lang="en"`` into ``vi``.
    """
    docs: set[str] = set()
    for path, block, source in pairs:
        _drop_media(source)
        # Only the ids the copy holds: a run left out of it (drop_untranslated_runs) keeps its
        # own ids on the translated block, or a link to them would lead nowhere.
        held = {
            (attr, i)
            for d in source.iter()
            if isinstance(d.tag, str)
            for attr in ("id", XML_ID)
            for i in (d.get(attr),)
            if i
        }
        for node in block.iter():
            if isinstance(node.tag, str):
                for attr in ("id", XML_ID):
                    if (attr, node.get(attr)) in held:
                        del node.attrib[attr]
        classes = (source.get("class") or "").split()
        source.set("class", " ".join([*classes, SRC_CLASS]))
        source.set("lang", source_lang)
        source.set(XML_LANG, source_lang)
        # The block's own tail (whitespace before the next block) stays after the translation.
        source.tail = "\n"
        block.addprevious(source)
        docs.add(path)
    if docs:
        _link_stylesheet(book, sorted(docs))
    return len(pairs)


def _drop_media(source: etree._Element) -> None:
    """Take pictures out of the English copy: an illustration inside a paragraph would print
    twice. The translated block, the book's own element, keeps it."""
    for node in [d for d in source.iterdescendants() if _name(d) in _MEDIA]:
        parent = node.getparent()
        while parent is not None:
            before = node.getprevious()
            tail = node.tail or ""
            if before is not None:
                before.tail = (before.tail or "") + tail
            else:
                parent.text = (parent.text or "") + tail
            parent.remove(node)
            # A link or span that only held the picture goes with it.
            if parent is source or len(parent) or (parent.text or "").strip():
                break
            node, parent = parent, parent.getparent()


class SourceCopies:
    """The paragraphs a bilingual book shows in both languages.

    :meth:`before` keeps a paragraph as it was, :meth:`after` says that its translation is in the
    book, and :meth:`write` puts the originals above the translations at the end.
    """

    def __init__(self, book: EpubBook) -> None:
        self._book = book
        self._toc_ids: dict[str, set[str]] = defaultdict(set)
        self._toc_labels: dict[str, set[str]] = defaultdict(set)
        for entry in book.toc():
            if entry.fragment:
                self._toc_ids[entry.path].add(unquote(entry.fragment))
            else:
                # Only whole-document entries match by text, and only inside their own file so a
                # title like "Wait" never suppresses prose with the same words elsewhere.
                self._toc_labels[entry.path].add(" ".join(entry.label.split()))
        # block → (document, copy taken before any of its text was replaced)
        self._sources: dict[etree._Element, tuple[str, etree._Element]] = {}
        self._translated: dict[etree._Element, None] = {}  # in the order of the book
        # block → its sentence runs whose translation was applied (long paragraphs only)
        self._runs: dict[etree._Element, set[etree._Element]] = defaultdict(set)

    def before(self, path: str, el: etree._Element, text: str) -> etree._Element | None:
        """The block to show in both languages for the line ``text`` in ``el``, or None."""
        if text in self._toc_labels[path]:
            return None  # a paragraph that repeats a TOC label is a styled title: one language
        block = pair_block(el, self._toc_ids[path])
        if block is not None and block not in self._sources:
            self._sources[block] = (path, copy.deepcopy(block))
        return block

    def after(self, block: etree._Element, el: etree._Element) -> None:
        self._translated.setdefault(block)
        if block is not el:
            self._runs[block].add(el)

    def write(self, *, source_lang: str) -> int:
        """Returns how many paragraphs are shown in both languages."""
        for block, done in self._runs.items():
            drop_untranslated_runs(block, self._sources[block][1], done)
        if not self._translated:
            return 0
        pairs = [(path, vi, en) for vi in self._translated for path, en in (self._sources[vi],)]
        return add_source_copies(self._book, pairs, source_lang=source_lang)


def drop_untranslated_runs(
    block: etree._Element, source: etree._Element, translated: Container[etree._Element]
) -> None:
    """Remove from the English copy the sentence runs whose translation was not applied.

    A long paragraph's runs are translated one by one; a run still in English (not translated
    yet, failed, a dry run) already shows once in the translated block, so the copy keeps only
    the runs that have a Vietnamese counterpart. Both blocks hold the same runs in the same
    order: the copy was taken before any of them changed.
    """
    while len(block) == 1 and block[0] not in translated:  # the runs' own wrapper
        block, source = block[0], source[0]
    for vi_run, en_run in zip(list(block), list(source), strict=True):
        if vi_run not in translated:
            source.remove(en_run)  # its tail (the gap to the next run) goes with it


def _link_stylesheet(book: EpubBook, docs: list[str]) -> None:
    css_path = posixpath.normpath(posixpath.join(posixpath.dirname(book.opf_path), CSS_PATH))
    if book.has(css_path):
        # A book exported by YomiFlow and imported again: refresh our own file.
        book.write_bytes(css_path, BILINGUAL_CSS.encode())
    else:
        book.add_item(css_path, "text/css", BILINGUAL_CSS.encode(), item_id=CSS_ID)
    for path in docs:
        root = book.document(path).getroot()
        head = root.find(f"{XHTML}head")
        if head is None:
            head = etree.Element(f"{XHTML}head")
            root.insert(0, head)
        href = quote(posixpath.relpath(css_path, posixpath.dirname(path) or "."))
        if any(
            _name(link) == "link" and link.get("href") == href for link in head.iter(f"{XHTML}link")
        ):
            continue
        # Last in <head>: on equal specificity the later rule wins over the book's own CSS.
        etree.SubElement(
            head, f"{XHTML}link", {"rel": "stylesheet", "type": "text/css", "href": href}
        )
