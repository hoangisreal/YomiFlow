"""XHTML and OPF text to a DOM and back: entities, broken markup, namespaces."""

from __future__ import annotations

import html.entities
import logging
import re

from lxml import etree

from yomiflow.content.epub.errors import EpubError
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
    "xhtml": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
    "ncx": "http://www.daisy.org/z3986/2005/ncx/",
}
XHTML = "{" + NS["xhtml"] + "}"
EPUB_TYPE = "{" + NS["epub"] + "}type"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


# Characters XML forbids (C0 controls but tab/newline/CR, U+FFFE/U+FFFF). Source XHTML cannot hold
# them, but a hand edit pasted from a word processor or a model reply can.
XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f" + chr(0xFFFE) + chr(0xFFFF) + "]")


_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]*);")
_XML_ENTITIES = frozenset({b"amp", b"lt", b"gt", b"quot", b"apos"})


def parser(*, recover: bool = False) -> etree.XMLParser:
    # Never fetch DTDs or expand external entities: EPUBs are untrusted input.
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        remove_blank_text=False,
        recover=recover,
    )


def numeric_entities(data: bytes) -> bytes:
    """Replace HTML named entities (``&nbsp;``) with numeric references XML can parse."""

    def repl(m: re.Match[bytes]) -> bytes:
        name = m.group(1)
        if name in _XML_ENTITIES:
            return m.group(0)
        codepoint = html.entities.name2codepoint.get(name.decode("ascii"))
        if codepoint is None:
            return m.group(0)
        return b"&#%d;" % codepoint

    return _ENTITY_RE.sub(repl, data)


_MARKUP = re.compile(
    r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<\?.*?\?>|<!.*?>"
    r"|<(/?)([A-Za-z_][\w:.-]*)((?:[^>\"']|\"[^\"]*\"|'[^']*')*?)(/?)>",
    re.DOTALL,
)
_TAG_TEXT = re.compile(r"<[^>]*>")
# HTML void elements never have content. Authoring tools write them unclosed (``<br>``); left on
# the balancing stack they would swallow every following sibling until the parent closes.
_VOID = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)


# HTML: a block start closes an open <p> (a paragraph never contains another block); without
# this an unclosed <p> nested every following paragraph inside it (test report 2026-12-15).
_CLOSES_P = frozenset(
    {"p", "div", "ul", "ol", "dl", "table", "blockquote", "pre", "section", "article", "aside"}
    | {"header", "footer", "figure", "h1", "h2", "h3", "h4", "h5", "h6"}
)
# Containers a <p> cannot be closed through: "<li><p>A<li>" must not close the outer <p>.
_P_SCOPE = frozenset({"div", "li", "td", "th", "dd", "dt", "blockquote", "section", "body"})
# "&" not starting an entity or character reference: escaped instead of dropped by recover mode.
_BARE_AMP = re.compile(r"&(?!#\d+;|#[xX][0-9a-fA-F]+;|[A-Za-z][A-Za-z0-9]*;)")


def local_name(el: etree._Element) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _local(tag: str) -> str:
    return tag.rpartition(":")[2].lower()


def balance_tags(markup: str, *, html: bool = True) -> tuple[str, int]:
    """Drop end tags that close nothing and close elements left open; returns (markup, fixes).

    With ``html`` set, HTML void elements are always self-closed and their end tags dropped.

    Malformed EPUB chapters (Google Docs exports, hand edits) mostly have stray ``</span>`` or
    unclosed ``<br>``/``<p>``. libxml2's recover mode stops at the first stray end tag and
    silently drops the rest of the chapter, so we repair these two cases ourselves.
    """
    out: list[str] = []
    stack: list[str] = []
    fixes = 0
    pos = 0
    for m in _MARKUP.finditer(markup):
        out.append(markup[pos : m.start()])
        pos = m.end()
        closing, tag, attrs, selfclose = m.group(1), m.group(2), m.group(3), m.group(4)
        if tag is None or selfclose:
            out.append(m.group(0))
        elif html and tag.rpartition(":")[2].lower() in _VOID:
            if closing:
                fixes += 1  # </br>: the open tag was already closed in place
            else:
                out.append(f"<{tag}{attrs}/>")
                fixes += 1
        elif not closing:
            if html and _local(tag) in _CLOSES_P:
                open_p = next(
                    (i for i in range(len(stack) - 1, -1, -1) if _local(stack[i]) == "p"), None
                )
                if open_p is not None and not any(
                    _local(t) in _P_SCOPE for t in stack[open_p + 1 :]
                ):
                    while len(stack) > open_p:
                        out.append(f"</{stack.pop()}>")
                        fixes += 1
            stack.append(tag)
            out.append(m.group(0))
        elif tag not in stack:
            fixes += 1  # stray end tag: nothing to close
        else:
            while stack[-1] != tag:
                out.append(f"</{stack.pop()}>")
                fixes += 1
            stack.pop()
            out.append(m.group(0))
    out.append(markup[pos:])
    while stack:
        out.append(f"</{stack.pop()}>")
        fixes += 1
    return "".join(out), fixes


def _body_chars(data: bytes) -> int:
    """Non-space characters of the text in ``data`` (tags stripped), for a text-loss check."""
    text = data.decode("utf-8", errors="replace")
    start = text.find("<body")
    text = html.unescape(_TAG_TEXT.sub("", text[start:] if start >= 0 else text))
    return sum(1 for c in text if not c.isspace())


def _dom_chars(root: etree._Element) -> int:
    body = root.find("{*}body")  # a page without xmlns counts the same way
    node = body if body is not None else root
    return sum(not c.isspace() for c in text_of(node))


def _first_tag(markup: str) -> re.Match[str] | None:
    """The root element's start tag (comments, doctype and declarations skipped)."""
    return next((m for m in _MARKUP.finditer(markup) if m.group(2)), None)


def _namespaced(tree: etree._ElementTree) -> etree._ElementTree:
    """An ``<html>`` page written without ``xmlns``, moved into the XHTML namespace.

    Home-made books leave it out and lenient readers show the page anyway; here every lookup is
    by namespace, so the whole chapter was skipped and stayed in English (review 2026-12-22).
    """
    root = tree.getroot()
    if root.tag != "html":
        return tree
    markup = etree.tostring(tree, encoding="unicode")
    first = _first_tag(markup)
    if first is None:
        return tree
    declared = f' xmlns="{NS["xhtml"]}"'
    if "epub" not in root.nsmap and " epub:" in markup:
        declared += f' xmlns:epub="{NS["epub"]}"'
    at = first.end(2)
    # The markup was just written by lxml, so recover mode has only an undeclared prefix to
    # forgive, never text to lose.
    fixed = etree.fromstring(
        (markup[:at] + declared + markup[at:]).encode("utf-8"), parser(recover=True)
    )
    return etree.ElementTree(fixed) if fixed is not None else tree


def parse_xml(data: bytes, *, name: str = "<xml>") -> etree._ElementTree:
    return _namespaced(_parse_xml(data, name=name))


def _parse_xml(data: bytes, *, name: str) -> etree._ElementTree:
    data = numeric_entities(data)
    try:
        return etree.ElementTree(etree.fromstring(data, parser()))
    except etree.XMLSyntaxError as exc:
        first_error = exc
    try:
        markup = data.decode("utf-8")
        markup, amps = _BARE_AMP.subn("&amp;", markup)
        # Void semantics are HTML-only: an OPF <meta> carries text.
        first = _first_tag(markup)
        is_html = NS["xhtml"] in markup or (first is not None and first.group(2) == "html")
        repaired, fixes = balance_tags(markup, html=is_html)
        fixes += amps
        tree = etree.ElementTree(etree.fromstring(repaired.encode("utf-8"), parser()))
    except UnicodeDecodeError, etree.XMLSyntaxError:
        pass
    else:
        logger.warning("%s không đúng chuẩn XML (%s); đã sửa %d thẻ lệch", name, first_error, fixes)
        return tree
    logger.warning("%s không đúng chuẩn XML (%s); đọc ở chế độ khôi phục", name, first_error)
    try:
        root = etree.fromstring(data, parser(recover=True))
    except etree.XMLSyntaxError:  # even recover mode gives up on an empty document
        root = None
    if root is None:
        raise coded(
            EpubError(f"không đọc được {name}: {first_error}"),
            "epub_unparsable",
            name=name,
            reason=str(first_error),
        ) from first_error
    expected, got = _body_chars(data), _dom_chars(root)
    # Recover mode can drop everything after the error; translating the rest silently would
    # publish a book with missing pages.
    if expected - got > max(20, expected // 200):
        raise coded(
            EpubError(
                f"{name}: XHTML bị lỗi ({first_error}); khôi phục sẽ làm mất "
                f"{expected - got} trên {expected} ký tự. Hãy sửa tệp (ví dụ bằng Sigil) "
                "rồi thử lại."
            ),
            "epub_malformed",
            name=name,
            lost=expected - got,
            total=expected,
        )
    return etree.ElementTree(root)


def text_of(el: etree._Element) -> str:
    """Concatenated text of ``el`` and its descendants (without ``el.tail``)."""
    return "".join(str(t) for t in el.itertext())
