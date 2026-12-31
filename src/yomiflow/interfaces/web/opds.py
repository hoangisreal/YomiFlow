"""Send exported books to a phone or e-reader over OPDS on the home network (ADR-0016).

A second, separate listener that the user turns on by hand. It is deliberately small:

- read-only (GET/HEAD), and it serves nothing but the ``.epub`` files under the library's
  ``out/`` folder, the same files ``/api/v1`` already lets the app download;
- ``/api/v1`` is never mounted here and the API's bearer token means nothing here, so opening
  this port to the LAN does not open the API (ADR-0011 stays loopback-only);
- every request needs HTTP Basic auth (user ``yomiflow`` + a PIN minted at each start), checked
  in constant time, with a lockout per client address after repeated wrong PINs;
- a client names a book only by the opaque id the feed gave it, never by a path, so there is
  nothing to traverse.

KOReader, Moon+ Reader and FBReader all speak OPDS 1.x catalogs with Basic auth.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import errno
import hashlib
import hmac
import html
import ipaddress
import logging
import re
import secrets
import socket
import stat
import sys
import threading
import time
import unicodedata
import zipfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, cast
from urllib.parse import quote

import uvicorn
from lxml import etree
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose
from uvicorn.protocols.http.h11_impl import H11Protocol

from yomiflow.content.epub.archive import ZIP_ERRORS
from yomiflow.content.epub.cover import MAX_COVER, _read, cover_type, find_cover
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import NS, parse_xml
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

USER = "yomiflow"
# Lower case without look-alikes (0/o, 1/l/i): typed on an e-reader's on-screen keyboard.
# 31 symbols ** 8 ≈ 8.5e11 guesses; with the lockout below that is out of reach on a LAN.
PIN_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"
PIN_LENGTH = 8
DEFAULT_PORT = 8789
MAX_FAILURES = 5  # wrong PINs from one address within FAILURE_WINDOW_S...
FAILURE_WINDOW_S = 300.0
LOCKOUT_S = 300.0  # ...lock that address out this long
MAX_TRACKED = 4096  # addresses remembered by the lockout; oldest are forgotten first
MAX_PER_CLIENT = 8  # connections one address may hold; a reader app opens a handful for covers
REQUEST_TIMEOUT_S = 10.0  # for the headers of a connection's first request
START_TIMEOUT_S = 5.0
STOP_TIMEOUT_S = 5.0

CATALOG = "application/atom+xml;profile=opds-catalog"
NAVIGATION = f"{CATALOG};kind=navigation"
ACQUISITION = f"{CATALOG};kind=acquisition"
EPUB = "application/epub+zip"
ATOM_NS = "http://www.w3.org/2005/Atom"
DCTERMS_NS = "http://purl.org/dc/terms/"
OPDS_NS = "http://opds-spec.org/2010/catalog"
REL_ACQUISITION = "http://opds-spec.org/acquisition"
REL_IMAGE = "http://opds-spec.org/image"
REL_THUMBNAIL = "http://opds-spec.org/image/thumbnail"
OTHER_SERIES = "Sách khác"

# Sent on every answer, 401 and 404 included. No CORS headers at all: no web page may read this.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'; sandbox",
    # The books are the user's own: no proxy or browser cache should keep a copy.
    "Cache-Control": "no-store",
}

# What services.export names a file: "<series> - T02 (vi).epub", "… (vi) (song ngữ).epub", and
# "… (vi) (2).epub" when the name was taken.
_EXPORT_NAME = re.compile(
    r"^(?P<series>.+?) - T(?P<ordinal>\d{1,4}) \(vi\)(?: \(song ngữ\))?(?: \(\d+\))?$"
)
_BOOK_ID = re.compile(r"^[0-9a-f]{16}$")
_SERIES_ID = re.compile(r"^[0-9a-f]{12}$")
# Characters XML 1.0 cannot carry: a stray one in a title would make the whole feed invalid.
# Lone surrogates come from a Linux file name that is not UTF-8 (surrogateescape).
_NOT_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")
_MAX_OPF = 2 << 20
# A title or author longer than this is cut: a crafted OPF could otherwise put megabytes into
# every feed (and into the metadata cache) per book.
MAX_TEXT = 500
# What reading someone else's zip can raise besides OSError and ZIP_ERRORS. Any file
# dropped into out/ must cost only its own entry, never the whole catalog.
_BROKEN_ZIP = (OSError, EpubError, *ZIP_ERRORS)


class SharingError(OSError):
    """Sharing could not start (port taken, no permission to listen). An OSError so the CLI
    reports it as one line like any other socket error."""


class SharingView(BaseModel):
    """What the Settings card shows: where to point the reader app and how to sign in."""

    running: bool
    urls: list[str]  # one per LAN address of this computer; empty when none was found
    port: int  # the port in use, or the one the next start will try
    user: str
    pin: str | None  # only while running


def new_pin() -> str:
    return "".join(secrets.choice(PIN_ALPHABET) for _ in range(PIN_LENGTH))


# ---------------------------------------------------------------------------- the library


@dataclass(frozen=True)
class Book:
    id: str
    path: Path
    title: str
    author: str | None
    series: str
    ordinal: int | None
    updated: datetime
    size: int
    stamp: str  # changes whenever the file does: keys the metadata and cover caches
    cover: bool = False
    cover_entry: str | None = None

    @property
    def series_id(self) -> str:
        return _digest(self.series)[:12]


def _digest(text: str) -> str:
    # surrogatepass: a non-UTF-8 file name still gets a stable id instead of failing the scan.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _clean(text: str) -> str:
    return _NOT_XML.sub("", text).strip()[:MAX_TEXT]


# What one EPUB said, by real path: (stamp, title, author, cover entry name). Kept per listener
# and pruned to the files of the last scan, so it never outgrows the library: an LRU smaller than
# the library missed on every entry of every feed (a page of covers took seconds at 1,000 books).
Memo = dict[str, tuple[str, str | None, str | None, str | None]]


def _epub_meta(path: str) -> tuple[str | None, str | None]:
    """``dc:title`` and the first ``dc:creator`` of an EPUB, read straight from the zip with the
    same bounded reads as the rest of ``epub/``."""
    try:
        with zipfile.ZipFile(path) as zf:
            container = _read(zf, "META-INF/container.xml", _MAX_OPF)
            if container is None:
                return None, None
            rootfile = parse_xml(container, name="container.xml").find(".//container:rootfile", NS)
            opf_path = rootfile.get("full-path") if rootfile is not None else None
            opf_data = _read(zf, opf_path, _MAX_OPF) if opf_path else None
            if opf_data is None:
                return None, None
            opf = parse_xml(opf_data, name=str(opf_path))
    except _BROKEN_ZIP as exc:
        logger.info("OPDS: no metadata for %s: %s", path, exc)
        return None, None
    title = opf.findtext(".//opf:metadata/dc:title", None, NS)
    author = opf.findtext(".//opf:metadata/dc:creator", None, NS)
    return (_clean(title) or None) if title else None, (_clean(author) or None) if author else None


def _cover_entry(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path) as zf:
            return find_cover(zf)
    except _BROKEN_ZIP as exc:
        logger.info("OPDS: no cover for %s: %s", path, exc)
        return None


def scan_books(out_dir: Path, memo: Memo | None = None) -> list[Book]:
    """Every ``.epub`` under ``out_dir``, sorted by series then volume.

    Listed again on each feed request so a new export shows up at once; a zip is opened only
    when ``memo`` has nothing for its current stamp. Hidden files (the exporter's
    ``.yomiflow-*.epub`` temp files) are skipped, and so is anything whose real path leaves
    ``out_dir`` (a symlink): the id names a file found here, never a path a client sent.
    """
    memo = {} if memo is None else memo
    try:
        root = out_dir.resolve(strict=True)
    except OSError:
        memo.clear()
        return []
    books: list[Book] = []
    seen: set[str] = set()
    for path in root.rglob("*"):
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts) or path.suffix.lower() != ".epub":
            continue
        try:
            real = path.resolve(strict=True)
            st = real.stat()
        except OSError:
            continue
        if not real.is_relative_to(root) or not real.is_file():
            continue
        if any(part.startswith(".") for part in real.relative_to(root).parts):
            continue
        stamp = f"{st.st_mtime_ns}-{st.st_size}"
        key = str(real)
        seen.add(key)
        known = memo.get(key)
        if known is None or known[0] != stamp:
            known = memo[key] = (stamp, *_epub_meta(key), _cover_entry(real))
        _, title, author, cover_entry = known
        # NFC: macOS may hand the name back decomposed.
        named = _EXPORT_NAME.match(unicodedata.normalize("NFC", path.stem))
        series = (_clean(named["series"]) or OTHER_SERIES) if named else OTHER_SERIES
        books.append(
            Book(
                id=_digest(rel.as_posix())[:16],
                path=real,
                title=title or path.stem,
                author=author,
                series=series,
                ordinal=int(named["ordinal"]) if named else None,
                updated=datetime.fromtimestamp(st.st_mtime, UTC),
                size=st.st_size,
                stamp=stamp,
                cover=cover_entry is not None,
                cover_entry=cover_entry,
            )
        )
    for gone in memo.keys() - seen:
        del memo[gone]
    books.sort(
        key=lambda b: (b.series == OTHER_SERIES, b.series.casefold(), b.ordinal or 0, b.title)
    )
    return books


def content_disposition(filename: str) -> str:
    """``attachment`` with an ASCII fallback name and the real one per RFC 5987/6266."""
    ascii_name = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename)
    # surrogateescape: a non-UTF-8 Linux file name goes out as its original bytes.
    encoded = quote(filename, safe="", errors="surrogateescape")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


# ---------------------------------------------------------------------------- the feeds


def _cover_of(book: Book) -> tuple[bytes, str] | None:
    """The cover read from the entry cached in ``book``, without touching ``epub.cover``'s LRU
    (a library larger than 256 books would miss on every cover request)."""
    if book.cover_entry is None:
        return None
    try:
        with zipfile.ZipFile(book.path) as zf:
            data = _read(zf, book.cover_entry, MAX_COVER)
    except _BROKEN_ZIP as exc:
        logger.info("OPDS: no cover for %s: %s", book.path, exc)
        return None
    kind = cover_type(book.cover_entry)
    if data is None or kind is None:
        return None
    return data, kind


def _unchanged(book: Book) -> bool:
    """Whether the file a listing found is still that regular file, at that real path (no
    symlink put anywhere on it since): a download or cover by id may then skip a rescan."""
    try:
        if book.path.resolve(strict=True) != book.path:
            return False
        st = book.path.stat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and f"{st.st_mtime_ns}-{st.st_size}" == book.stamp


def _stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sub(parent: etree._Element, tag: str, text: str | None = None, **attrs: str) -> etree._Element:
    # Bare names are Atom elements: a tag without a namespace would serialize as xmlns="".
    el = etree.SubElement(parent, tag if tag.startswith("{") else f"{{{ATOM_NS}}}{tag}", attrs)
    if text is not None:
        el.text = _clean(text)
    return el


def _feed(feed_id: str, title: str, self_href: str, kind: str, books: list[Book]) -> etree._Element:
    # Atom as the default namespace (key None): lxml takes it, its stubs only type str keys.
    nsmap = cast("dict[str, str]", {None: ATOM_NS, "dc": DCTERMS_NS, "opds": OPDS_NS})
    root = etree.Element(f"{{{ATOM_NS}}}feed", nsmap=nsmap)
    _sub(root, "id", feed_id)
    _sub(root, "title", title)
    newest = max((b.updated for b in books), default=datetime.now(UTC))
    _sub(root, "updated", _stamp(newest))
    author = _sub(root, "author")
    _sub(author, "name", "YomiFlow")
    _sub(root, "link", rel="self", href=self_href, type=kind)
    _sub(root, "link", rel="start", href="/opds", type=NAVIGATION)
    return root


def _xml(root: etree._Element) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="utf-8")


def navigation_feed(books: list[Book]) -> bytes:
    """The start page: "all books", then one entry per series."""
    root = _feed("urn:yomiflow:opds", "YomiFlow", "/opds", NAVIGATION, books)
    entries: list[tuple[str, str, str, list[Book]]] = [
        ("urn:yomiflow:opds:all", "Tất cả sách", "/opds/all", books)
    ]
    by_series: dict[str, list[Book]] = {}
    for book in books:
        by_series.setdefault(book.series, []).append(book)
    for series, group in by_series.items():
        sid = group[0].series_id
        entries.append((f"urn:yomiflow:opds:series:{sid}", series, f"/opds/series/{sid}", group))
    for entry_id, title, href, group in entries:
        entry = _sub(root, "entry")
        _sub(entry, "id", entry_id)
        _sub(entry, "title", title)
        newest = max((b.updated for b in group), default=datetime.now(UTC))
        _sub(entry, "updated", _stamp(newest))
        _sub(entry, "content", f"{len(group)} cuốn", type="text")
        _sub(entry, "link", rel="subsection", href=href, type=ACQUISITION)
    return _xml(root)


def acquisition_feed(feed_id: str, title: str, self_href: str, books: list[Book]) -> bytes:
    root = _feed(feed_id, title, self_href, ACQUISITION, books)
    _sub(root, "link", rel="up", href="/opds", type=NAVIGATION)
    for book in books:
        entry = _sub(root, "entry")
        _sub(entry, "id", f"urn:yomiflow:book:{book.id}")
        _sub(entry, "title", book.title)
        if book.author:
            _sub(_sub(entry, "author"), "name", book.author)
        _sub(entry, "updated", _stamp(book.updated))
        _sub(entry, f"{{{DCTERMS_NS}}}language", "vi")
        if book.ordinal is not None:
            _sub(entry, "summary", f"{book.series} · Tập {book.ordinal}", type="text")
        if book.cover:
            cover = f"/opds/cover/{book.id}"
            _sub(entry, "link", rel=REL_IMAGE, href=cover)
            _sub(entry, "link", rel=REL_THUMBNAIL, href=cover)
        _sub(
            entry,
            "link",
            rel=REL_ACQUISITION,
            href=f"/opds/book/{book.id}.epub",
            type=EPUB,
            length=str(book.size),
        )
    return _xml(root)


# ---------------------------------------------------------------------------- the app


class Lockout:
    """Wrong PINs per client address. Requests without credentials do not count: every reader
    app first asks without them and only then answers the 401 challenge."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._locked: dict[str, float] = {}

    def locked_for(self, client: str) -> float:
        """Seconds left on this address's lockout (0 when it may try)."""
        until = self._locked.get(client)
        if until is None:
            return 0.0
        left = until - self._clock()
        if left <= 0:
            del self._locked[client]
            return 0.0
        return left

    def failed(self, client: str) -> None:
        now = self._clock()
        recent = [t for t in self._failures.pop(client, []) if now - t < FAILURE_WINDOW_S]
        recent.append(now)
        if len(recent) >= MAX_FAILURES:
            self._locked[client] = now + LOCKOUT_S
            logger.warning(
                "OPDS: %s khóa %d giây sau %d lần sai PIN", client, LOCKOUT_S, MAX_FAILURES
            )
        else:
            self._failures[client] = recent  # re-inserted last: dict order = least recent first
        for table in (self._failures, self._locked):
            while len(table) > MAX_TRACKED:
                del table[next(iter(table))]

    def succeeded(self, client: str) -> None:
        self._failures.pop(client, None)


def _credentials_ok(header: str, pin: str) -> bool:
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        raw = base64.b64decode(value.strip(), validate=True)
    except binascii.Error, ValueError:
        return False
    user, sep, password = raw.partition(b":")
    # Both compared every time, in constant time; the PIN ignores case (on-screen keyboards).
    user_ok = hmac.compare_digest(user, USER.encode())
    pin_ok = hmac.compare_digest(password.lower(), pin.encode())
    return bool(sep) & user_ok & pin_ok


class BasicAuthGate:
    """Plain ASGI so nothing reaches the routes unchecked; adds the security headers to every
    answer, refusals included."""

    def __init__(self, app: ASGIApp, pin: str, lockout: Lockout) -> None:
        self.app = app
        self._pin = pin
        self._lockout = lockout

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            await WebSocketClose(code=1008)(scope, receive, send)
            return

        async def secured(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in SECURITY_HEADERS.items():
                    headers.setdefault(name, value)
            await send(message)

        client = (scope.get("client") or ("", 0))[0]
        if left := self._lockout.locked_for(client):
            await _too_many(left)(scope, receive, secured)
            return
        header = Headers(scope=scope).get("authorization")
        if header and _credentials_ok(header, self._pin):
            self._lockout.succeeded(client)
            await self.app(scope, receive, secured)
            return
        if header:
            self._lockout.failed(client)
            if left := self._lockout.locked_for(client):
                await _too_many(left)(scope, receive, secured)
                return
        challenge = {"WWW-Authenticate": 'Basic realm="YomiFlow", charset="UTF-8"'}
        await PlainTextResponse("cần tên và mã PIN", 401, headers=challenge)(
            scope, receive, secured
        )


def _too_many(left: float) -> Response:
    return PlainTextResponse(
        "sai mã PIN quá nhiều lần; thử lại sau",
        429,
        headers={"Retry-After": str(max(1, round(left)))},
    )


def create_opds_app(
    out_dir: Path, pin: str, *, clock: Callable[[], float] = time.monotonic
) -> ASGIApp:
    """The OPDS listener's whole surface: six GET routes over ``out_dir`` behind Basic auth."""

    def feed(body: bytes, kind: str) -> Response:
        return Response(body, media_type=kind)

    # Only the listener's own event loop touches these (async routes), so no lock is needed.
    memo: Memo = {}
    listed: dict[str, Book] = {}

    def scan() -> list[Book]:
        books = scan_books(out_dir, memo)
        listed.clear()
        listed.update((b.id, b) for b in books)
        return books

    def find(book_id: str) -> Book | None:
        if not _BOOK_ID.fullmatch(book_id):
            return None
        # A reader fetches one cover per entry right after a feed: reuse that listing while
        # the file is unchanged instead of walking out/ again for each.
        known = listed.get(book_id)
        if known is not None and _unchanged(known):
            return known
        return next((b for b in scan() if b.id == book_id), None)

    async def downloads(_request: Request) -> Response:
        links = "".join(
            f'<li><a href="/opds/book/{b.id}.epub">{html.escape(b.title)}</a>'
            f" · {html.escape(b.series)} · {b.size // 1024} KiB</li>"
            for b in scan()
        )
        page = (
            '<!doctype html><html lang="vi"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>YomiFlow · EPUB</title><h1>Tải sách / <span lang="en">Download EPUB</span></h1>'
            + (f"<ul>{links}</ul>" if links else "<p>Chưa có sách / No exported books</p>")
            + "</html>"
        )
        # The sandbox otherwise blocks even a user clicking an attachment link.
        csp = SECURITY_HEADERS["Content-Security-Policy"] + " allow-downloads"
        return Response(page, media_type="text/html", headers={"Content-Security-Policy": csp})

    async def start(_request: Request) -> Response:
        return feed(navigation_feed(scan()), NAVIGATION)

    async def everything(_request: Request) -> Response:
        books = scan()
        return feed(
            acquisition_feed("urn:yomiflow:opds:all", "Tất cả sách", "/opds/all", books),
            ACQUISITION,
        )

    async def series(request: Request) -> Response:
        sid = str(request.path_params["sid"])
        if not _SERIES_ID.fullmatch(sid):
            return PlainTextResponse("không có bộ này", 404)
        books = [b for b in scan() if b.series_id == sid]
        if not books:
            return PlainTextResponse("không có bộ này", 404)
        href = f"/opds/series/{sid}"
        body = acquisition_feed(f"urn:yomiflow:opds:series:{sid}", books[0].series, href, books)
        return feed(body, ACQUISITION)

    async def book(request: Request) -> Response:
        found = find(str(request.path_params["bid"]))
        if found is None:
            return PlainTextResponse("không có sách này", 404)
        return FileResponse(
            found.path,
            media_type=EPUB,
            headers={"Content-Disposition": content_disposition(found.path.name)},
        )

    async def cover(request: Request) -> Response:
        found = find(str(request.path_params["bid"]))
        image = _cover_of(found) if found else None
        if image is None:
            return PlainTextResponse("không có bìa", 404)
        data, kind = image
        return Response(data, media_type=kind)

    async def home(_request: Request) -> Response:
        return RedirectResponse("/opds", 302)

    app = Starlette(
        routes=[
            Route("/", home, methods=["GET"]),
            Route("/books", downloads, methods=["GET"]),
            Route("/opds", start, methods=["GET"]),
            Route("/opds/all", everything, methods=["GET"]),
            Route("/opds/series/{sid}", series, methods=["GET"]),
            Route("/opds/book/{bid}.epub", book, methods=["GET"]),
            Route("/opds/cover/{bid}", cover, methods=["GET"]),
        ]
    )
    return BasicAuthGate(app, pin, Lockout(clock))


# ---------------------------------------------------------------------------- the listener


def lan_addresses() -> list[str]:
    """This computer's IPv4 addresses that a phone on the same network could reach.

    The UDP ``connect`` only asks the OS which interface would route to a documentation
    address (TEST-NET-1); no packet is sent. The hostname lookup adds the other interfaces it
    knows. Loopback and link-local addresses are left out; private ones come first, and among
    them the routed one: Docker, VPN and VM adapters have private addresses too, and a phone
    can reach none of them.
    """
    found: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            found.append(probe.getsockname()[0])
    except OSError:
        pass  # no route at all (offline)
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        found += [str(info[4][0]) for info in infos]
    except OSError:
        pass
    usable: list[ipaddress.IPv4Address] = []
    for text in dict.fromkeys(found):
        try:
            addr = ipaddress.IPv4Address(text)
        except ValueError:
            continue
        if not (addr.is_loopback or addr.is_link_local or addr.is_unspecified):
            usable.append(addr)
    usable.sort(key=lambda a: not a.is_private)  # stable: the routed address stays first
    return [str(a) for a in usable]


# Windows: WSAEADDRINUSE, and WSAEACCES, which is what a port reserved by Hyper-V/WSL or held
# exclusively by another program gives there (on POSIX EACCES means a privileged port instead).
_WIN_PORT_TAKEN = {10048, 10013}


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform != "win32":
            # As uvicorn does: turning sharing off and on again must not wait out TIME_WAIT.
            # Not on Windows, where SO_REUSEADDR lets a second program take a port in use.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", port))
        sock.listen(64)
    except OSError as err:
        sock.close()
        if err.errno == errno.EADDRINUSE or getattr(err, "winerror", None) in _WIN_PORT_TAKEN:
            raise coded(
                SharingError(
                    f"cổng {port} đang bận: đổi opds_port trong mục [run] của config.toml"
                ),
                "opds_port_busy",
                port=port,
            ) from err
        raise coded(
            SharingError(f"không mở được cổng {port}: {err.strerror or err}"),
            "opds_start_failed",
            port=port,
            reason=str(err.strerror or err),
        ) from err
    return sock


class _LanProtocol(H11Protocol):
    """HTTP for a port open to the home network. uvicorn counts every open connection against
    its limit and waits forever for a first request, so one device holding connections open,
    without the PIN, turned every reader away with a 503. Here an address holds a few at once,
    and one that has not finished its first request in time is closed."""

    _held: ClassVar[Counter[tuple[int, str]]] = Counter()  # (server, address) → open now

    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        self._key = (id(self.server_state), self.client[0] if self.client else "")
        self._held[self._key] += 1
        self._deadline = self.loop.call_later(REQUEST_TIMEOUT_S, self._close_if_silent)
        if self._held[self._key] > MAX_PER_CLIENT:
            transport.abort()

    def connection_lost(self, exc: Exception | None) -> None:
        self._deadline.cancel()
        self._held[self._key] -= 1
        if self._held[self._key] <= 0:
            del self._held[self._key]
        super().connection_lost(exc)

    def _close_if_silent(self) -> None:
        if self.cycle is None:  # set once the first request's headers are complete
            self.transport.abort()


class OpdsShare:
    """Starts and stops the listener in a background thread of the sidecar / ``serve`` process.

    Never started by itself: sharing lasts until it is turned off or the process ends, so a
    library is not left open to the network by a switch flipped weeks ago (ADR-0016).
    """

    def __init__(self, out_dir: Path, port: int) -> None:
        self._out_dir = out_dir
        self._port = port
        self._lock = threading.Lock()
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._sock: socket.socket | None = None
        self._pin: str | None = None
        self._urls: list[str] = []
        self._bound = port

    def status(self) -> SharingView:
        with self._lock:
            return self._view()

    def _view(self) -> SharingView:
        running = self._thread is not None and self._thread.is_alive()
        return SharingView(
            running=running,
            urls=list(self._urls) if running else [],
            port=self._bound if running else self._port,
            user=USER,
            pin=self._pin if running else None,
        )

    def start(self) -> SharingView:
        """Start sharing, or return the running share unchanged (same PIN: a second click must
        not break the address already typed into the reader)."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._view()
            self._shutdown()
            sock = _listen(self._port)
            pin = new_pin()
            config = uvicorn.Config(
                create_opds_app(self._out_dir, pin),
                log_level="warning",
                log_config=None,
                lifespan="off",
                # The lockout keys on the socket's peer; a forwarded-for header must not move it.
                proxy_headers=False,
                # Nothing here speaks WebSocket: without this an Upgrade request would reach
                # the websockets handshake parser before the PIN is checked.
                ws="none",
                http=_LanProtocol,
                server_header=False,
                limit_concurrency=32,
                timeout_keep_alive=5,
                timeout_graceful_shutdown=1,
            )
            server = uvicorn.Server(config)
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, name="opds-share", daemon=True
            )
            thread.start()
            deadline = time.monotonic() + START_TIMEOUT_S
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.02)
            self._server, self._thread, self._sock, self._pin = server, thread, sock, pin
            if not server.started:
                reason = "stopped" if not thread.is_alive() else "timeout"
                self._shutdown()
                raise coded(
                    SharingError("máy chủ OPDS không khởi động được"),
                    "opds_start_failed",
                    port=self._port,
                    reason=reason,
                )
            self._bound = sock.getsockname()[1]
            self._urls = [f"http://{ip}:{self._bound}/opds" for ip in lan_addresses()]
            logger.info("OPDS: chia sẻ out/ trên cổng %d", self._bound)
            return self._view()

    def stop(self) -> SharingView:
        with self._lock:
            self._shutdown()
            return self._view()

    def _shutdown(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(STOP_TIMEOUT_S)
            if self._thread.is_alive():
                logger.warning("OPDS: luồng chia sẻ chưa dừng sau %.0f giây", STOP_TIMEOUT_S)
        if self._sock is not None:
            self._sock.close()
        if self._server is not None:
            logger.info("OPDS: đã dừng chia sẻ")
        self._server = self._thread = self._sock = None
        self._pin = None
        self._urls = []
