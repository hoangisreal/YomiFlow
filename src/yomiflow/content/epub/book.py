"""Read an EPUB container, expose its OPF/spine/nav, and write it back in place.

Only documents that were opened with :meth:`EpubBook.document` (or replaced via
:meth:`EpubBook.write_bytes`) are re-serialized; every other entry keeps its original bytes and
compression so fonts, images and untouched XHTML round-trip byte for byte.
"""

from __future__ import annotations

import hashlib
import html.entities
import logging
import os
import posixpath
import re
import secrets
import zipfile
import zlib
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import quote, unquote

from lxml import etree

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
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"
NCX_TYPE = "application/x-dtbncx+xml"
XHTML_TYPES = frozenset({"application/xhtml+xml", "text/html"})
# Characters XML forbids (C0 controls but tab/newline/CR, U+FFFE/U+FFFF). Source XHTML cannot hold
# them, but a hand edit pasted from a word processor or a model reply can.
XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f" + chr(0xFFFE) + chr(0xFFFF) + "]")

# Untrusted zips are checked from their central directory before anything is read, and each
# entry is then read in small chunks that stop at its declared size: zf.read() would inflate up
# to 2 GiB before truncating to a (possibly lying) declared size.
MAX_ENTRIES = 10_000
MAX_UNCOMPRESSED = 1 << 30  # 1 GiB; light novels with art are well under 200 MB
MAX_RATIO = 100  # text compresses ~5-10x; zip bombs reach 1000x
_RATIO_MIN_SIZE = 1 << 20
# What a hostile or damaged zip may raise besides BadZipFile: encrypted entries (RuntimeError),
# unknown compression (NotImplementedError), corrupt streams (zlib.error, EOFError), bad headers.
ZIP_ERRORS = (
    zipfile.BadZipFile,
    RuntimeError,
    NotImplementedError,
    zlib.error,
    EOFError,
    ValueError,
)

ENCRYPTION = "META-INF/encryption.xml"
_ENC = "{http://www.w3.org/2001/04/xmlenc#}"
# Font obfuscation (not DRM): the font is only scrambled with a key from the book's identifier.
IDPF_OBFUSCATION = "http://www.idpf.org/2008/embedding"
ADOBE_OBFUSCATION = "http://ns.adobe.com/pdf/enc#RC"
_OBFUSCATION = frozenset({IDPF_OBFUSCATION, ADOBE_OBFUSCATION})

_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]*);")
_XML_ENTITIES = frozenset({b"amp", b"lt", b"gt", b"quot", b"apos"})


class EpubError(Exception):
    """The file is not a readable EPUB (bad zip, missing container/OPF, broken XML)."""


_OCF_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_CHUNK = 1 << 16


def _read_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Read one entry in bounded chunks.

    A positive read size makes zipfile inflate at most one chunk at a time and stop at the
    declared size; an entry that really holds more then fails its CRC instead of filling RAM.
    """
    out = bytearray()
    with zf.open(info) as fh:
        while chunk := fh.read(_CHUNK):
            out += chunk
    return bytes(out)


def _container_path(uri: str) -> str:
    """CipherReference URIs are relative to the container root; tolerate a leading slash."""
    return posixpath.normpath(unquote(uri).lstrip("/"))


def _check_zip(source: Path, infos: list[zipfile.ZipInfo]) -> None:
    odd = [i.filename for i in infos if i.compress_type not in _OCF_METHODS]
    if odd:  # OCF allows only stored and deflate; others also bypass bounded reads
        raise _too_big(f"{source}: kiểu nén zip không được hỗ trợ ở {odd[0]}", source)
    if len(infos) > MAX_ENTRIES:
        raise _too_big(f"{source}: {len(infos)} mục trong zip (giới hạn {MAX_ENTRIES})", source)
    total = sum(i.file_size for i in infos)
    if total > MAX_UNCOMPRESSED:
        raise _too_big(f"{source}: {total} byte khi giải nén (giới hạn {MAX_UNCOMPRESSED})", source)
    for i in infos:
        if i.file_size > _RATIO_MIN_SIZE and i.file_size > MAX_RATIO * max(i.compress_size, 1):
            raise _too_big(
                f"{source}: {i.filename} có tỉ lệ nén trên {MAX_RATIO}:1 (zip bomb?)", source
            )


def _too_big(message: str, source: Path) -> EpubError:
    """A zip this reader refuses to unpack (method, entry count, size, ratio)."""
    return coded(EpubError(message), "epub_unsafe_zip", name=source.name)


def _parser(*, recover: bool = False) -> etree.XMLParser:
    # Never fetch DTDs or expand external entities: EPUBs are untrusted input.
    return etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        remove_blank_text=False,
        recover=recover,
    )


def _numeric_entities(data: bytes) -> bytes:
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
        (markup[:at] + declared + markup[at:]).encode("utf-8"), _parser(recover=True)
    )
    return etree.ElementTree(fixed) if fixed is not None else tree


def parse_xml(data: bytes, *, name: str = "<xml>") -> etree._ElementTree:
    return _namespaced(_parse_xml(data, name=name))


def _parse_xml(data: bytes, *, name: str) -> etree._ElementTree:
    data = _numeric_entities(data)
    try:
        return etree.ElementTree(etree.fromstring(data, _parser()))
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
        tree = etree.ElementTree(etree.fromstring(repaired.encode("utf-8"), _parser()))
    except UnicodeDecodeError, etree.XMLSyntaxError:
        pass
    else:
        logger.warning("%s không đúng chuẩn XML (%s); đã sửa %d thẻ lệch", name, first_error, fixes)
        return tree
    logger.warning("%s không đúng chuẩn XML (%s); đọc ở chế độ khôi phục", name, first_error)
    try:
        root = etree.fromstring(data, _parser(recover=True))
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


def resolve_href(base_path: str, href: str) -> str:
    """Resolve an href found in ``base_path`` to a zip entry name (fragment dropped)."""
    href = unquote(href.split("#", 1)[0])
    if not href:
        return base_path
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_path), href))


@dataclass(frozen=True)
class ManifestItem:
    id: str
    href: str
    media_type: str
    path: str
    properties: frozenset[str] = frozenset()

    @property
    def is_xhtml(self) -> bool:
        return self.media_type in XHTML_TYPES


@dataclass(frozen=True)
class SpineItem:
    idref: str
    linear: bool


@dataclass(frozen=True)
class TocEntry:
    label: str
    path: str
    fragment: str
    depth: int


@dataclass
class _Entry:
    info: zipfile.ZipInfo
    data: bytes


@dataclass
class EpubBook:
    source: Path
    _entries: dict[str, _Entry]
    _order: list[str]
    opf_path: str
    opf: etree._ElementTree
    manifest: dict[str, ManifestItem]
    spine: list[SpineItem]
    _docs: dict[str, etree._ElementTree] = field(default_factory=dict)
    _replaced: set[str] = field(default_factory=set)
    _opf_dirty: bool = False
    obfuscated: dict[str, str] = field(default_factory=dict)  # zip path → algorithm
    _folded: dict[str, list[str]] | None = None  # casefolded name → entries, built on demand
    # Spine entries that name no readable document: a chapter readers cannot show either, or show
    # by guessing. Import reports them (``coverage_gaps``).
    unreadable: list[str] = field(default_factory=list)

    # ---------------------------------------------------------------- reading
    @classmethod
    def open(cls, path: str | os.PathLike[str], *, name: str | None = None) -> EpubBook:
        """``name``: what the user calls the file, for errors. The library opens its own copy,
        whose name (a digest) means nothing to them."""
        file = Path(path)
        source = Path(name) if name else file
        try:
            with zipfile.ZipFile(file) as zf:
                infos = zf.infolist()
                _check_zip(source, infos)
                entries = {i.filename: _Entry(i, _read_entry(zf, i)) for i in infos}
                order = [i.filename for i in infos]
        except (*ZIP_ERRORS, OSError) as exc:
            raise coded(
                EpubError(f"{source}: không đọc được tệp zip ({exc})"),
                "epub_bad_zip",
                name=source.name,
                reason=str(exc),
            ) from exc
        container = entries.get("META-INF/container.xml")
        if container is None:
            raise coded(
                EpubError(f"{source}: thiếu META-INF/container.xml"),
                "epub_no_container",
                name=source.name,
            )
        rootfile = parse_xml(container.data, name="container.xml").find(".//container:rootfile", NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        if not opf_path or opf_path not in entries:
            raise coded(
                EpubError(f"{source}: không tìm thấy tệp OPF ({opf_path!r})"),
                "epub_no_opf",
                name=source.name,
            )
        opf = parse_xml(entries[opf_path].data, name=opf_path)
        manifest: dict[str, ManifestItem] = {}
        for item in opf.iterfind(".//opf:manifest/opf:item", NS):
            item_id, href = item.get("id"), item.get("href")
            if not item_id or not href:
                continue
            manifest[item_id] = ManifestItem(
                id=item_id,
                href=href,
                media_type=item.get("media-type", ""),
                path=resolve_href(opf_path, href),
                properties=frozenset((item.get("properties") or "").split()),
            )
        refs = [
            (ref, itemref.get("linear", "yes") != "no")
            for itemref in opf.iterfind(".//opf:spine/opf:itemref", NS)
            if (ref := itemref.get("idref"))
        ]
        spine = [SpineItem(idref=ref, linear=linear) for ref, linear in refs if ref in manifest]
        book = cls(source, entries, order, opf_path, opf, manifest, spine)
        book._match_letter_case()
        book.unreadable = [
            manifest[ref].path if ref in manifest else ref
            for ref in dict.fromkeys(ref for ref, _linear in refs)
            if ref not in manifest or book._is_lost(manifest[ref])
        ]
        book._read_encryption()
        return book

    def _match_letter_case(self) -> None:
        """Point documents whose file name differs only in letter case at the real entry.

        Books made on Windows or macOS name ``c2.xhtml`` a file stored as ``C2.xhtml``; the
        chapter was dropped without a word (review 2026-12-22). Only a single candidate that no
        other manifest item names counts: anything else stays missing and is reported.
        """
        named = {i.path for i in self.manifest.values()}
        for key, item in self.manifest.items():
            if not (item.is_xhtml or item.media_type == NCX_TYPE) or item.path in self._entries:
                continue
            path = self.entry_name(item.path)
            if path != item.path and path not in named:
                self.manifest[key] = replace(item, path=path)

    def entry_name(self, path: str) -> str:
        """``path``, or the one zip entry that differs from it only in letter case."""
        if path in self._entries:
            return path
        if self._folded is None:
            self._folded = {}
            for name in self._order:
                self._folded.setdefault(name.casefold(), []).append(name)
        found = self._folded.get(path.casefold(), [])
        return found[0] if len(found) == 1 and found[0] in self._entries else path

    def _is_lost(self, item: ManifestItem) -> bool:
        """A spine page :meth:`spine_documents` leaves out although it should hold text."""
        if "nav" in item.properties:
            return False
        page = item.is_xhtml or item.path.lower().endswith((".xhtml", ".html", ".htm"))
        return page and not (item.is_xhtml and item.path in self._entries)

    def names(self) -> list[str]:
        return list(self._order)

    def has(self, path: str) -> bool:
        return path in self._entries

    def read_bytes(self, path: str) -> bytes:
        if path in self._docs:
            return self._serialize(self._docs[path])
        try:
            return self._entries[path].data
        except KeyError as exc:
            raise EpubError(f"không có mục {path!r} trong {self.source}") from exc

    def item_by_path(self, path: str) -> ManifestItem | None:
        return next((i for i in self.manifest.values() if i.path == path), None)

    def spine_documents(self, *, linear_only: bool = False) -> list[ManifestItem]:
        """Each document once, at its first place: a spine may list one twice (invalid, but
        readers show it), and a second pass would clean, segment and translate it again."""
        items: dict[str, ManifestItem] = {}
        for s in self.spine:
            item = self.manifest[s.idref]
            if item.is_xhtml and (s.linear or not linear_only) and item.path in self._entries:
                items.setdefault(item.path, item)
        return list(items.values())

    def document(self, path: str) -> etree._ElementTree:
        """Parsed XHTML document; it will be re-serialized on :meth:`save`."""
        if path not in self._docs:
            self._docs[path] = parse_xml(self.read_bytes(path), name=path)
        return self._docs[path]

    def _read_encryption(self) -> None:
        """Accept font obfuscation, refuse real encryption (DRM) with a clear message."""
        entry = self._entries.get(ENCRYPTION)
        if entry is None:
            return
        root = parse_xml(entry.data, name=ENCRYPTION).getroot()
        drm: list[str] = []
        for data in root.iter(f"{_ENC}EncryptedData"):
            method = data.find(f"{_ENC}EncryptionMethod")
            ref = data.find(f".//{_ENC}CipherReference")
            algorithm = method.get("Algorithm", "") if method is not None else ""
            uri = _container_path(ref.get("URI", "") if ref is not None else "")
            if algorithm in _OBFUSCATION:
                self.obfuscated[uri] = algorithm
            else:
                drm.append(uri)
        if drm:
            raise coded(
                EpubError(
                    f"{self.source}: sách bị khóa DRM ({len(drm)} tệp, ví dụ {drm[0]}); "
                    "YomiFlow chỉ mở được EPUB không có DRM"
                ),
                "epub_drm",
                name=self.source.name,
            )

    def _identifier_element(self) -> etree._Element | None:
        """The ``dc:identifier`` the package names as unique, else the first one.

        Converters often leave ``unique-identifier`` dangling; reading the key for obfuscated
        fonts and replacing the identifier must agree on one element.
        """
        uid = self.opf.getroot().get("unique-identifier")
        ids = list(self.opf.iterfind(".//opf:metadata/dc:identifier", NS))
        return next((el for el in ids if el.get("id") == uid), ids[0] if ids else None)

    def unique_identifier(self) -> str:
        el = self._identifier_element()
        return (el.text or "").strip() if el is not None else ""

    def _unique_identifier(self) -> str:
        el = self._identifier_element()
        return el.text or "" if el is not None else ""

    def _uuid_key(self) -> bytes | None:
        """Adobe's key: the 16 bytes of the book's UUID identifier (not always the unique one)."""
        ids = [self._unique_identifier()] + [
            el.text or "" for el in self.opf.iterfind(".//opf:metadata/dc:identifier", NS)
        ]
        for value in ids:
            hexed = re.sub(r"[^0-9a-fA-F]", "", value.strip().removeprefix("urn:uuid:"))
            if value.strip().lower().startswith("urn:uuid:") and len(hexed) == 32:
                return bytes.fromhex(hexed)
        return None

    def font_bytes(self, path: str) -> bytes:
        """A font's real bytes: obfuscated fonts are XOR-ed back with the identifier key."""
        data = self.read_bytes(path)
        algorithm = self.obfuscated.get(path)
        if algorithm == IDPF_OBFUSCATION:
            # OCF: SHA-1 of the unique identifier without XML whitespace (not all Unicode spaces)
            uid = re.sub(r"[ \t\r\n]", "", self._unique_identifier())
            key, n = hashlib.sha1(uid.encode()).digest(), 1040
        elif algorithm == ADOBE_OBFUSCATION and (adobe := self._uuid_key()) is not None:
            key, n = adobe, 1024
        else:
            return data
        head = bytes(b ^ key[i % len(key)] for i, b in enumerate(data[:n]))
        return head + data[n:]

    def metadata(self, tag: str) -> list[str]:
        return [
            (el.text or "").strip()
            for el in self.opf.iterfind(f".//opf:metadata/dc:{tag}", NS)
            if (el.text or "").strip()
        ]

    @property
    def title(self) -> str:
        titles = self.metadata("title")
        return titles[0] if titles else self.source.stem

    def toc(self) -> list[TocEntry]:
        """Table of contents from the EPUB 3 nav document, falling back to the NCX."""
        nav = next((i for i in self.manifest.values() if "nav" in i.properties), None)
        if nav is not None and nav.path in self._entries:
            tree = parse_xml(self._entries[nav.path].data, name=nav.path)
            for nav_el in tree.iter(f"{XHTML}nav"):
                if nav_el.get(f"{{{NS['epub']}}}type") == "toc" or nav_el.get("id") == "toc":
                    return self._toc_from_nav(nav.path, nav_el)
        ncx = next(
            (i for i in self.manifest.values() if i.media_type == "application/x-dtbncx+xml"),
            None,
        )
        if ncx is not None and ncx.path in self._entries:
            tree = parse_xml(self._entries[ncx.path].data, name=ncx.path)
            entries: list[TocEntry] = []
            for point in tree.iter(f"{{{NS['ncx']}}}navPoint"):
                text = point.find("ncx:navLabel/ncx:text", NS)
                content = point.find("ncx:content", NS)
                if content is None or not content.get("src"):
                    continue
                src = content.get("src", "")
                depth = sum(1 for a in point.iterancestors() if a.tag == point.tag)
                entries.append(
                    TocEntry(
                        label=(text.text or "").strip() if text is not None else "",
                        path=self.entry_name(resolve_href(ncx.path, src)),
                        fragment=src.partition("#")[2],
                        depth=depth,
                    )
                )
            return entries
        return []

    def _toc_from_nav(self, nav_path: str, nav_el: etree._Element) -> list[TocEntry]:
        entries = []
        for a in nav_el.iter(f"{XHTML}a"):
            href = a.get("href")
            if not href:
                continue
            depth = sum(1 for anc in a.iterancestors() if anc.tag == f"{XHTML}ol") - 1
            entries.append(
                TocEntry(
                    label=" ".join(text_of(a).split()),
                    path=self.entry_name(resolve_href(nav_path, href)),
                    fragment=href.partition("#")[2],
                    depth=max(depth, 0),
                )
            )
        return entries

    # ---------------------------------------------------------------- editing
    def write_bytes(self, path: str, data: bytes) -> None:
        """Replace the content of an existing entry (e.g. a rewritten stylesheet)."""
        if path not in self._entries:
            raise EpubError(f"không có mục {path!r} để thay")
        self._docs.pop(path, None)
        self._entries[path].data = data
        self._replaced.add(path)

    def put_container_file(self, path: str, data: bytes) -> None:
        """Add or replace a container file outside the OPF manifest (e.g. ``META-INF/...``).

        EPUBCheck forbids listing ``META-INF/*`` entries in ``<manifest>``, so Apple Books
        display options must be written through this method rather than :meth:`add_item`.
        """
        if path in self._entries:
            self.write_bytes(path, data)
            return
        self._entries[path] = _Entry(zipfile.ZipInfo(path), data)
        self._order.append(path)
        self._replaced.add(path)

    def add_item(self, path: str, media_type: str, data: bytes, *, item_id: str) -> ManifestItem:
        """Add a new file to the zip and the manifest (e.g. a stylesheet added on export).

        ``item_id`` gets a numeric suffix if the manifest already uses it; ``path`` must be new.
        """
        if path in self._entries:
            raise EpubError(f"mục {path!r} đã có trong sách")
        metadata_dir = posixpath.dirname(self.opf_path)
        href = quote(posixpath.relpath(path, metadata_dir or "."))
        unique, n = item_id, 1
        while unique in self.manifest:
            n += 1
            unique = f"{item_id}-{n}"
        manifest = self.opf.find(".//opf:manifest", NS)
        if manifest is None:
            raise EpubError("tệp OPF không có <manifest>")
        etree.SubElement(
            manifest,
            f"{{{NS['opf']}}}item",
            {"id": unique, "href": href, "media-type": media_type},
        )
        item = ManifestItem(id=unique, href=href, media_type=media_type, path=path)
        self.manifest[unique] = item
        # ZipInfo's fixed 1980 date: re-exporting the same book does not change this entry.
        self._entries[path] = _Entry(zipfile.ZipInfo(path), data)
        self._order.append(path)
        self._replaced.add(path)
        self._opf_dirty = True
        return item

    def remove_item(self, item_id: str) -> None:
        """Drop a manifest item and its zip entry (used for fonts we strip)."""
        item = self.manifest.pop(item_id)
        for el in self.opf.iterfind(".//opf:manifest/opf:item", NS):
            if el.get("id") == item_id:
                parent = el.getparent()
                if parent is not None:
                    parent.remove(el)
        self._entries.pop(item.path, None)
        self._docs.pop(item.path, None)
        if item.path in self._order:
            self._order.remove(item.path)
        self._opf_dirty = True
        if self.obfuscated.pop(item.path, None) is not None:
            self._drop_encryption_entry(item.path)

    def _drop_encryption_entry(self, path: str) -> None:
        """An encryption.xml entry for a removed file would make reading systems choke."""
        root = parse_xml(self._entries[ENCRYPTION].data, name=ENCRYPTION).getroot()
        for data in list(root.iter(f"{_ENC}EncryptedData")):
            ref = data.find(f".//{_ENC}CipherReference")
            uri = _container_path(ref.get("URI", "") if ref is not None else "")
            parent = data.getparent()
            if uri == path and parent is not None:
                parent.remove(data)
        if len(root) == 0:
            self._entries.pop(ENCRYPTION)
            self._order.remove(ENCRYPTION)
            return
        self._entries[ENCRYPTION].data = etree.tostring(
            root, xml_declaration=True, encoding="utf-8"
        )
        self._replaced.add(ENCRYPTION)

    def set_language(self, lang: str, *, source: str = "en") -> None:
        """Set ``lang``/``xml:lang`` on every spine document and ``dc:language`` in the OPF.

        Marks of the ``source`` language on inner elements (``<body lang="en">``,
        ``<p xml:lang="en-US">``) change too, or reading apps hyphenate and speak Vietnamese
        with English rules (or break lines as Japanese); other languages (a Japanese name in
        ``lang="ja"`` inside an English book) are left alone.
        """
        docs = [i.path for i in self.spine_documents()]
        docs += [i.path for i in self.manifest.values() if "nav" in i.properties]
        for path in dict.fromkeys(docs):
            if not self.has(path):
                continue
            root = self.document(path).getroot()
            root.set("lang", lang)
            root.set(XML_LANG, lang)
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                for attr in ("lang", XML_LANG):
                    value = el.get(attr)
                    if value is not None and value.lower().split("-")[0] == source:
                        el.set(attr, lang)
        for item in self.manifest.values():
            if item.media_type == "application/x-dtbncx+xml" and self.has(item.path):
                ncx_root = self.document(item.path).getroot()
                if (ncx_root.get(XML_LANG) or source).lower().split("-")[0] == source:
                    ncx_root.set(XML_LANG, lang)
        metadata = self.opf.find(".//opf:metadata", NS)
        if metadata is None:
            raise EpubError("tệp OPF không có <metadata>")
        langs = metadata.findall("dc:language", NS)
        if not langs:
            el = etree.SubElement(metadata, f"{{{NS['dc']}}}language")
            langs = [el]
        langs[0].text = lang
        for extra in langs[1:]:
            metadata.remove(extra)
        package = self.opf.getroot()
        if package.get(XML_LANG):
            package.set(XML_LANG, lang)
        self._opf_dirty = True

    def set_left_to_right(self) -> int:
        """Turn pages left to right: ``page-progression-direction`` on the spine and Kindle's
        ``primary-writing-mode`` meta (a Japanese book is right to left and vertical).
        Returns how many settings changed."""
        changed = 0
        spine = self.opf.find(".//opf:spine", NS)
        if spine is not None and spine.get("page-progression-direction") == "rtl":
            spine.set("page-progression-direction", "ltr")
            changed += 1
        for meta in self.opf.iterfind(".//opf:metadata/opf:meta[@name='primary-writing-mode']", NS):
            if (meta.get("content") or "").startswith("vertical"):
                meta.set("content", "horizontal-lr")
                changed += 1
        if changed:
            self._opf_dirty = True
        return changed

    def series(self) -> tuple[str, int] | None:
        """(series name, position) from the EPUB 3 collection, else Calibre's meta."""
        metadata = self.opf.find(".//opf:metadata", NS)
        if metadata is None:
            return None
        for el in metadata.iterfind("opf:meta[@property='belongs-to-collection']", NS):
            ref = f"#{el.get('id', '')}"
            refined = {
                m.get("property"): (m.text or "").strip()
                for m in metadata.iterfind("opf:meta[@refines]", NS)
                if m.get("refines") == ref
            }
            if refined.get("collection-type") == "series":
                position = refined.get("group-position", "")
                return (el.text or "").strip(), int(position) if position.isdigit() else 0
        name = metadata.find("opf:meta[@name='calibre:series']", NS)
        if name is None:
            return None
        index = metadata.find("opf:meta[@name='calibre:series_index']", NS)
        raw = (index.get("content", "") if index is not None else "").split(".")[0]
        return name.get("content", ""), int(raw) if raw.isdigit() else 0

    def set_series(self, name: str, position: int) -> None:
        """Name the series and this book's place in it, replacing what the source said.

        EPUB 3 readers (Apple Books, Thorium, KOReader) read the collection; Calibre and older
        apps read its own meta, which stays valid in EPUB 3 as a legacy OPF 2 meta.
        """
        metadata = self.opf.find(".//opf:metadata", NS)
        if metadata is None:
            raise EpubError("tệp OPF không có <metadata>")
        old_ids = set()
        for el in list(metadata.iterfind("opf:meta", NS)):
            if el.get("property") == "belongs-to-collection":
                old_ids.add(f"#{el.get('id', '')}")
                metadata.remove(el)
            elif el.get("name") in ("calibre:series", "calibre:series_index"):
                metadata.remove(el)
        for el in list(metadata.iterfind("opf:meta[@refines]", NS)):
            if el.get("refines") in old_ids:
                metadata.remove(el)
        meta = f"{{{NS['opf']}}}meta"
        if (self.opf.getroot().get("version") or "").startswith("3"):
            collection = etree.SubElement(metadata, meta, {"property": "belongs-to-collection"})
            collection.set("id", "yomiflow-series")
            collection.text = name
            for prop, value in (("collection-type", "series"), ("group-position", str(position))):
                el = etree.SubElement(metadata, meta, {"refines": "#yomiflow-series"})
                el.set("property", prop)
                el.text = value
        etree.SubElement(metadata, meta, {"name": "calibre:series", "content": name})
        etree.SubElement(metadata, meta, {"name": "calibre:series_index", "content": str(position)})
        self._opf_dirty = True

    def set_title(self, title: str) -> None:
        titles = self.opf.findall(".//opf:metadata/dc:title", NS)
        if not titles:
            raise EpubError("tệp OPF không có <dc:title>")
        titles[0].text = title
        self._opf_dirty = True

    def set_identifier(self, value: str) -> None:
        """Replace the unique identifier, re-keying obfuscated fonts that stay in the book.

        The obfuscation key comes from the identifier, so a kept font must be scrambled again
        with the new key or reading systems would decode garbage.
        """
        real = {path: self.font_bytes(path) for path in self.obfuscated if self.has(path)}
        package = self.opf.getroot()
        metadata = self.opf.find(".//opf:metadata", NS)
        if metadata is None:
            raise EpubError("tệp OPF không có <metadata>")
        target = self._identifier_element()
        if target is None:
            target = etree.SubElement(metadata, f"{{{NS['dc']}}}identifier")
        if not target.get("id"):
            target.set("id", "yomiflow-uid")
        package.set("unique-identifier", target.get("id") or "yomiflow-uid")
        # First among identifiers: readers take the Adobe font key from the first urn:uuid.
        metadata.remove(target)
        first = metadata.find("dc:identifier", NS)
        if first is not None:
            first.addprevious(target)
        else:
            metadata.insert(0, target)
        old = target.text or ""
        target.text = value
        self._opf_dirty = True
        for path, data in real.items():
            self.write_bytes(path, data)  # plain font…
            self.write_bytes(path, self.font_bytes(path))  # …XOR-ed with the new key
        ncx = next(
            (i for i in self.manifest.values() if i.media_type == "application/x-dtbncx+xml"),
            None,
        )
        if ncx is not None and self.has(ncx.path):
            for meta in self.document(ncx.path).getroot().iter(f"{{{NS['ncx']}}}meta"):
                if meta.get("name") == "dtb:uid" and meta.get("content", "").strip() in {
                    old.strip(),
                    "",
                }:
                    meta.set("content", value)

    # ---------------------------------------------------------------- writing
    @staticmethod
    def _serialize(tree: etree._ElementTree) -> bytes:
        # tostring() on the ElementTree keeps the DOCTYPE and top-level comments/PIs.
        return etree.tostring(tree, encoding="utf-8", xml_declaration=True)

    def save(self, out: str | os.PathLike[str]) -> Path:
        """Write the book; ``mimetype`` first and stored, other entries in original order."""
        out_path = Path(out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        order = [n for n in self._order if n != "mimetype"]
        # Not mkstemp: its 0600 survives the rename, so a book exported to a shared folder was
        # unreadable to anyone else. Mode 0o666 lets the umask decide, as for any new file
        # (reading the umask with os.umask() would briefly change it for every job thread).
        tmp = str(out_path.parent / f".yomiflow-{secrets.token_hex(8)}.epub")
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666))
        try:
            with zipfile.ZipFile(tmp, "w") as zf:
                mimetype = self._entries.get("mimetype")
                data = mimetype.data if mimetype else b"application/epub+zip"
                zf.writestr(zipfile.ZipInfo("mimetype"), data, compress_type=zipfile.ZIP_STORED)
                for name in order:
                    entry = self._entries[name]
                    if name == self.opf_path and self._opf_dirty:
                        payload = self._serialize(self.opf)
                    elif name in self._docs:
                        payload = self._serialize(self._docs[name])
                    else:
                        payload = entry.data
                    if (
                        name in self._docs
                        or name in self._replaced
                        or (name == self.opf_path and self._opf_dirty)
                    ):
                        info = zipfile.ZipInfo(name, date_time=entry.info.date_time)
                        info.compress_type = zipfile.ZIP_DEFLATED
                        info.external_attr = entry.info.external_attr
                        zf.writestr(info, payload)
                    else:
                        zf.writestr(entry.info, payload, compress_type=entry.info.compress_type)
            os.replace(tmp, out_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return out_path


_LEAKED_TAG = re.compile(r"<\s*/?\s*t\d+\s*/?\s*>")


def validate_epub(path: str | os.PathLike[str]) -> list[str]:
    """Post-build structural validation of a written EPUB archive (Trucheman pattern).

    Runs without external tools: checks OCF ``mimetype`` placement/compression, path safety,
    container/OPF parsing, strict XML well-formedness of every spine document, and that no
    YomiFlow placeholder tag (``<tN>``) leaked into visible text.
    """
    target = Path(path)
    issues: list[str] = []
    try:
        with zipfile.ZipFile(target) as zf:
            infos = zf.infolist()
            if not infos:
                return ["archive is empty"]
            first = infos[0]
            if first.filename != "mimetype":
                issues.append(f"first zip entry is {first.filename!r}, expected 'mimetype'")
            elif first.compress_type != zipfile.ZIP_STORED:
                issues.append("mimetype entry must be stored uncompressed")
            elif first.file_size != len(b"application/epub+zip") or (
                _read_entry(zf, first) != b"application/epub+zip"
            ):
                issues.append("mimetype entry content is not 'application/epub+zip'")
            for info in infos:
                parts = info.filename.split("/")
                if info.filename.startswith("/") or ".." in parts:
                    issues.append(f"unsafe zip entry path: {info.filename!r}")
    except (zipfile.BadZipFile, OSError) as exc:
        return [f"cannot open zip: {exc}"]

    try:
        book = EpubBook.open(target)
    except EpubError as exc:
        issues.append(f"invalid EPUB container/OPF: {exc}")
        return issues

    spine = book.spine_documents()
    if not spine:
        issues.append("OPF spine has no readable XHTML documents")
    for item in spine:
        try:
            # Strict parse without recovery: ``parse_xml`` silently repairs broken XHTML.
            root = etree.fromstring(_numeric_entities(book.read_bytes(item.path)), _parser())
        except (EpubError, etree.XMLSyntaxError) as exc:
            issues.append(f"broken XML in {item.path}: {exc}")
            continue
        if m := _LEAKED_TAG.search(text_of(root)):
            issues.append(f"leaked placeholder {m.group(0)!r} in {item.path}")
    return issues
