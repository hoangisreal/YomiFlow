"""Translator's notes as footnotes in the exported book (ADR-0019).

Each note becomes a superscript link at the end of its block and an ``<aside>`` collected at the
end of the same content document, with a link back. Both are added to the original DOM next to
the translated text, like every other export edit (ADR-0001); nothing is rebuilt. EPUB 3 books
get ``epub:type="noteref"``/``"footnote"`` so reading apps show the note as a pop-up; EPUB 2
books, where those attributes and ``<aside>`` are not valid, get plain links and a ``<div>``.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, field

from lxml import etree

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.markup import NS, XHTML, XML_BAD

EPUB_TYPE = "{" + NS["epub"] + "}type"
CSS_NAME = "yomiflow-notes.css"
# Small and quiet: the note must not compete with the text, and a reading app's own footnote
# pop-up ignores most of it anyway.
CSS = """a.yf-noteref { text-decoration: none; }
sup.yf-noteref-sup { font-size: 0.7em; line-height: 0; vertical-align: super; }
.yf-tn { font-size: 0.85em; margin: 0.4em 0 0; }
.yf-tn p { margin: 0; text-indent: 0; }
.yf-tn-list { margin-top: 2em; border-top: 1px solid currentColor; padding-top: 0.5em; }
"""


@dataclass
class _Doc:
    body: etree._Element
    ids: set[str]
    asides: list[etree._Element] = field(default_factory=list)
    number: int = 0


class FootnoteWriter:
    """Collects notes per content document while export applies translations, then writes the
    note list at the end of each document and one small stylesheet."""

    def __init__(self, book: EpubBook) -> None:
        self.book = book
        self.epub3 = (book.opf.getroot().get("version") or "").startswith("3")
        self._docs: dict[str, _Doc | None] = {}
        self.count = 0

    def _doc(self, doc_path: str) -> _Doc | None:
        if doc_path not in self._docs:
            root = self.book.document(doc_path).getroot()
            body = root.find(f"{XHTML}body")
            ids = {i for el in root.iter() if isinstance(el.tag, str) and (i := el.get("id"))}
            self._docs[doc_path] = None if body is None else _Doc(body, ids)
        return self._docs[doc_path]

    def _free_number(self, doc: _Doc) -> int:
        """The next number whose two ids the book does not use already (ids must be unique)."""
        n = doc.number + 1
        while f"yf-tn-{n}" in doc.ids or f"yf-tnref-{n}" in doc.ids:
            n += 1
        doc.number = n
        doc.ids |= {f"yf-tn-{n}", f"yf-tnref-{n}"}
        return n

    def _el(self, parent: etree._Element, tag: str, **attrs: str) -> etree._Element:
        # A local xmlns:epub where the document has none: valid XML, and the rest of the
        # document keeps its declarations exactly as they were.
        nsmap = {"epub": NS["epub"]} if self.epub3 and "epub_type" in attrs else None
        el = etree.SubElement(parent, f"{XHTML}{tag}", nsmap=nsmap)
        for key, value in attrs.items():
            if key == "epub_type":
                if self.epub3:
                    el.set(EPUB_TYPE, value)
            else:
                el.set(key.rstrip("_"), value)
        return el

    def add(self, doc_path: str, block: etree._Element, text: str) -> bool:
        """Mark ``block`` (already translated) with a note; False when the document has no
        ``<body>`` to put the note list in, so no dangling link is written either."""
        doc = self._doc(doc_path)
        safe = XML_BAD.sub("", text).strip()
        if doc is None or not safe:
            return False
        n = self._free_number(doc)
        sup = self._el(block, "sup", class_="yf-noteref-sup")
        ref = self._el(
            sup,
            "a",
            epub_type="noteref",
            href=f"#yf-tn-{n}",
            id=f"yf-tnref-{n}",
            class_="yf-noteref",
        )
        ref.text = str(n)
        holder = etree.Element(f"{XHTML}div")  # detached: appended to the body in finish()
        aside = self._el(
            holder,
            "aside" if self.epub3 else "div",
            epub_type="footnote",
            id=f"yf-tn-{n}",
            class_="yf-tn",
        )
        p = self._el(aside, "p")
        back = self._el(p, "a", href=f"#yf-tnref-{n}", class_="yf-tn-back")
        back.text = str(n)
        back.tail = ". " + safe
        doc.asides.append(aside)
        self.count += 1
        return True

    def finish(self) -> int:
        """Write the collected notes; returns how many. A book without notes is left as it was:
        no stylesheet, no list, not a byte changed."""
        used = {path: doc for path, doc in self._docs.items() if doc is not None and doc.asides}
        if not used:
            return 0
        css_path = self._stylesheet()
        for path, doc in used.items():
            box = etree.SubElement(doc.body, f"{XHTML}div")
            box.set("class", "yf-tn-list")
            for aside in doc.asides:
                box.append(aside)
            self._link(path, css_path)
        return self.count

    def _stylesheet(self) -> str:
        base = posixpath.dirname(self.book.opf_path)
        path = posixpath.join(base, CSS_NAME) if base else CSS_NAME
        n = 1
        while self.book.has(path):  # a book that already ships a file of that name
            n += 1
            stem = f"yomiflow-notes-{n}.css"
            path = posixpath.join(base, stem) if base else stem
        self.book.add_item(path, "text/css", CSS.encode("utf-8"), item_id="yf-tn-css")
        return path

    def _link(self, doc_path: str, css_path: str) -> None:
        root = self.book.document(doc_path).getroot()
        head = root.find(f"{XHTML}head")
        if head is None:
            return  # the notes still read as a list at the end, just without the small type
        link = etree.SubElement(head, f"{XHTML}link")
        link.set("rel", "stylesheet")
        link.set("type", "text/css")
        link.set("href", posixpath.relpath(css_path, posixpath.dirname(doc_path) or "."))
