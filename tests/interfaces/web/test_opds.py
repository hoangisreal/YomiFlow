"""OPDS sharing on the home network (ADR-0016): a separate, read-only, PIN-guarded listener that
serves only the EPUBs in the library's out/ folder, started and stopped through /api/v1."""

import base64
import os
import socket
import sys
import unicodedata
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lxml import etree
from starlette.testclient import TestClient as StarletteClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, Resource, build_epub

from yomiflow.content.epub import cover as epub_cover
from yomiflow.interfaces import cli
from yomiflow.interfaces.web import opds
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of, coded
from yomiflow.usecases.config import ConfigError, Settings

PIN = "abcd2345"
ATOM = "{http://www.w3.org/2005/Atom}"
PNG = b"\x89PNG\r\n\x1a\n" + b"fixture-cover" * 4
CHAPTERS = [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)]


def _auth(user: str = "yomiflow", pin: str = PIN) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{pin}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def out(tmp_path: Path) -> Path:
    folder = tmp_path / "data" / "out"
    build_epub(folder / "Hoa Gió - T01 (vi).epub", CHAPTERS, title="Gió đầu mùa")
    build_epub(
        folder / "Hoa Gió - T02 (vi).epub",
        CHAPTERS,
        title="Gió cuối mùa",
        resources=[Resource("Images/cover.png", "image/png", PNG, "cover-img")],
    )
    build_epub(folder / "Trăng Lạnh - T01 (vi).epub", CHAPTERS, title="Trăng lạnh")
    build_epub(folder / "ghi chú.epub", CHAPTERS, title="Không theo bộ")
    build_epub(folder / ".yomiflow-0123abcd.epub", CHAPTERS)  # an export being written
    (folder / "notes.txt").write_text("not a book", encoding="utf-8")
    return folder


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def client(out: Path, clock: Clock) -> StarletteClient:
    return StarletteClient(opds.create_opds_app(out, PIN, clock=clock), base_url="http://lan")


def _feed(client: StarletteClient, path: str) -> etree._Element:
    reply = client.get(path, headers=_auth())
    assert reply.status_code == 200, reply.text
    return etree.fromstring(reply.content)


def _entries(feed: etree._Element) -> list[etree._Element]:
    return feed.findall(f"{ATOM}entry")


def _book_links(feed: etree._Element) -> list[str]:
    return [
        str(link.get("href"))
        for link in feed.iter(f"{ATOM}link")
        if link.get("rel") == opds.REL_ACQUISITION
    ]


# ---------------------------------------------------------------------------- feeds


def test_start_feed_is_an_opds_navigation_feed_grouped_by_series(client: StarletteClient) -> None:
    reply = client.get("/opds", headers=_auth())
    assert reply.status_code == 200
    assert reply.headers["content-type"] == opds.NAVIGATION
    feed = etree.fromstring(reply.content)
    assert feed.tag == f"{ATOM}feed"
    for tag in ("id", "title", "updated"):
        assert feed.findtext(f"{ATOM}{tag}")
    titles = [e.findtext(f"{ATOM}title") for e in _entries(feed)]
    assert titles == ["Tất cả sách", "Hoa Gió", "Trăng Lạnh", opds.OTHER_SERIES]
    for entry in _entries(feed):
        (link,) = entry.findall(f"{ATOM}link")
        assert link.get("rel") == "subsection" and link.get("type") == opds.ACQUISITION
        assert entry.findtext(f"{ATOM}id") and entry.findtext(f"{ATOM}updated")


def test_all_books_feed_lists_every_export_once(client: StarletteClient) -> None:
    reply = client.get("/opds/all", headers=_auth())
    assert reply.headers["content-type"] == opds.ACQUISITION
    feed = etree.fromstring(reply.content)
    titles = [e.findtext(f"{ATOM}title") for e in _entries(feed)]
    # Series order, then volume; the hidden temp file and the .txt are not books.
    assert titles == ["Gió đầu mùa", "Gió cuối mùa", "Trăng lạnh", "Không theo bộ"]
    links = _book_links(feed)
    assert len(links) == 4 and all(h.startswith("/opds/book/") for h in links)
    for entry in _entries(feed):
        acq = next(
            link for link in entry.findall(f"{ATOM}link") if link.get("rel") == opds.REL_ACQUISITION
        )
        assert acq.get("type") == "application/epub+zip"
        assert int(str(acq.get("length"))) > 0
    assert feed.find(f"{ATOM}entry/{{http://purl.org/dc/terms/}}language") is not None


def test_series_feed_and_unknown_series(client: StarletteClient) -> None:
    start = _feed(client, "/opds")
    hrefs = {
        e.findtext(f"{ATOM}title"): e.find(f"{ATOM}link").get("href")  # type: ignore[union-attr]
        for e in _entries(start)
    }
    series = _feed(client, str(hrefs["Hoa Gió"]))
    assert series.findtext(f"{ATOM}title") == "Hoa Gió"
    assert [e.findtext(f"{ATOM}title") for e in _entries(series)] == [
        "Gió đầu mùa",
        "Gió cuối mùa",
    ]
    assert client.get("/opds/series/000000000000", headers=_auth()).status_code == 404
    assert client.get("/opds/series/..%2F..", headers=_auth()).status_code == 404


def test_a_bilingual_book_stays_in_its_series(out: Path) -> None:
    build_epub(out / "Hoa Gió - T02 (vi) (song ngữ).epub", CHAPTERS, title="Gió (song ngữ)")
    # A second copy of the user's, and a name macOS stored decomposed.
    build_epub(
        out / unicodedata.normalize("NFD", "Hoa Gió - T03 (vi) (song ngữ).epub"),
        CHAPTERS,
        title="B",
    )
    books = [b for b in opds.scan_books(out) if b.series == "Hoa Gió"]
    assert [(b.ordinal, b.title) for b in books] == [
        (1, "Gió đầu mùa"),
        (2, "Gió (song ngữ)"),
        (2, "Gió cuối mùa"),
        (3, "B"),
    ]
    assert [b.title for b in opds.scan_books(out) if b.series == opds.OTHER_SERIES] == [
        "Không theo bộ"
    ]


def test_download_serves_the_file_with_a_utf8_name(client: StarletteClient, out: Path) -> None:
    feed = _feed(client, "/opds/all")
    href = _book_links(feed)[0]
    reply = client.get(href, headers=_auth())
    assert reply.status_code == 200
    assert reply.headers["content-type"] == "application/epub+zip"
    assert reply.content == (out / "Hoa Gió - T01 (vi).epub").read_bytes()
    disposition = reply.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="Hoa Gi_ - T01 (vi).epub"')
    assert "filename*=UTF-8''Hoa%20Gi%C3%B3%20-%20T01%20%28vi%29.epub" in disposition
    assert reply.headers["x-content-type-options"] == "nosniff"
    assert "access-control-allow-origin" not in reply.headers


def test_cover_is_linked_only_when_the_book_has_one(client: StarletteClient) -> None:
    feed = _feed(client, "/opds/all")
    covers = [
        str(link.get("href"))
        for link in feed.iter(f"{ATOM}link")
        if link.get("rel") == opds.REL_IMAGE
    ]
    assert len(covers) == 1
    reply = client.get(covers[0], headers=_auth())
    assert reply.status_code == 200
    assert reply.headers["content-type"] == "image/png" and reply.content == PNG


def test_a_large_library_reads_each_zip_once(
    client: StarletteClient, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Readers fetch a cover per entry, each a lookup by id: with a few hundred books, rereading
    every zip on every request (or an LRU smaller than the library) made a page of covers take
    seconds. Each file is read once until it changes; a changed or removed file is noticed."""
    metas: list[str] = []
    covers_found: list[str] = []
    real_meta = opds._epub_meta
    real_cover = epub_cover.find_cover

    def counted(path: str) -> tuple[str | None, str | None]:
        metas.append(path)
        return real_meta(path)

    def counted_cover(zf: zipfile.ZipFile) -> str | None:
        covers_found.append(str(zf.filename))
        return real_cover(zf)

    monkeypatch.setattr(opds, "_epub_meta", counted)
    monkeypatch.setattr(opds, "find_cover", counted_cover)
    covers = [
        str(link.get("href"))
        for link in _feed(client, "/opds/all").iter(f"{ATOM}link")
        if link.get("rel") == opds.REL_IMAGE
    ]
    assert len(metas) == 4 and len(covers_found) == 4
    # Even if epub.cover's LRU is evicted (as happens past 256 books), covers stay cached.
    epub_cover._cover_entry.cache_clear()
    for _ in range(3):
        _feed(client, "/opds/all")
        _feed(client, "/opds")
        assert client.get(covers[0], headers=_auth()).status_code == 200
        for href in _book_links(_feed(client, "/opds/all")):
            assert client.get(href, headers=_auth()).status_code == 200
    assert len(metas) == 4 and len(covers_found) == 4
    changed = out / "Trăng Lạnh - T01 (vi).epub"
    old_mtime = changed.stat().st_mtime_ns
    build_epub(changed, CHAPTERS, title="Trăng lạnh, bản sửa")
    os.utime(changed, ns=(old_mtime + 2_000_000_000, old_mtime + 2_000_000_000))
    titles = [e.findtext(f"{ATOM}title") for e in _entries(_feed(client, "/opds/all"))]
    assert "Trăng lạnh, bản sửa" in titles and len(metas) == 5 and len(covers_found) == 5
    (out / "ghi chú.epub").unlink()
    assert len(_entries(_feed(client, "/opds/all"))) == 3


def test_a_download_rechecks_the_file_it_listed(client: StarletteClient, out: Path) -> None:
    href = _book_links(_feed(client, "/opds/all"))[0]
    target = out / "Hoa Gió - T01 (vi).epub"
    target.unlink()
    assert client.get(href, headers=_auth()).status_code == 404
    elsewhere = build_epub(out.parent / "books" / "secret.epub", CHAPTERS, title="Bản gốc")
    try:
        target.symlink_to(elsewhere)
    except OSError:
        pytest.skip("no symlinks on this system")
    assert client.get(href, headers=_auth()).status_code == 404


def test_characters_xml_cannot_carry_are_dropped(out: Path) -> None:
    (book, *_rest) = opds.scan_books(out)
    odd = opds.Book(**{**book.__dict__, "title": "Tập\x01 một\x1f", "author": "A\x0bB"})
    feed = etree.fromstring(opds.acquisition_feed("urn:x", "X", "/opds/all", [odd]))
    assert feed.findtext(f"{ATOM}entry/{ATOM}title") == "Tập một"
    assert feed.findtext(f"{ATOM}entry/{ATOM}author/{ATOM}name") == "AB"


def test_content_disposition_escapes_quotes() -> None:
    header = opds.content_disposition('a"b\\c ổ.epub')
    assert header.startswith('attachment; filename="a_b_c _.epub"; ')
    assert header.endswith("filename*=UTF-8''a%22b%5Cc%20%E1%BB%95.epub")


def _broken_epubs(folder: Path) -> None:
    """Two files no exporter writes but a user may drop into out/: an entry flagged as
    encrypted, and a deflate stream that does not decompress."""
    container = (
        b'<?xml version="1.0"?><container version="1.0" '
        b'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
        b'<rootfile full-path="c.opf" media-type="application/oebps-package+xml"/>'
        b"</rootfiles></container>"
    )
    locked = folder / "locked.epub"
    with zipfile.ZipFile(locked, "w") as zf:
        zf.writestr("META-INF/container.xml", container)
    data = bytearray(locked.read_bytes())
    for magic, flags in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        at = data.find(magic)
        data[at + flags] |= 1  # general purpose bit 0: encrypted
    locked.write_bytes(bytes(data))
    garbled = folder / "garbled.epub"
    with zipfile.ZipFile(garbled, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("META-INF/container.xml", container * 20)
    data = bytearray(garbled.read_bytes())
    data[60:80] = b"\xff" * 20
    garbled.write_bytes(bytes(data))


def test_a_broken_epub_does_not_break_the_catalog(client: StarletteClient, out: Path) -> None:
    _broken_epubs(out)
    feed = _feed(client, "/opds/all")
    titles = [e.findtext(f"{ATOM}title") for e in _entries(feed)]
    assert {"locked", "garbled"} <= set(titles) and len(titles) == 6
    for book in opds.scan_books(out):
        if book.title in {"locked", "garbled"}:
            assert client.get(f"/opds/cover/{book.id}", headers=_auth()).status_code == 404


def test_huge_metadata_is_cut(tmp_path: Path) -> None:
    build_epub(tmp_path / "big.epub", CHAPTERS, title="T" * 100_000)
    (book,) = opds.scan_books(tmp_path)
    assert len(book.title) <= opds.MAX_TEXT


@pytest.mark.skipif(sys.platform != "linux", reason="only Linux allows non-UTF-8 file names")
def test_a_file_name_that_is_not_utf8_does_not_break_the_catalog(
    client: StarletteClient, out: Path
) -> None:
    odd = os.fsencode(out) + b"/T\xff - T03 (vi).epub"
    with open(odd, "wb") as fh:
        fh.write((out / "Hoa Gió - T01 (vi).epub").read_bytes())
    feed = _feed(client, "/opds/all")
    assert len(_entries(feed)) == 5
    for href in _book_links(feed):
        reply = client.get(href, headers=_auth())
        assert reply.status_code == 200, href
        assert "\r" not in reply.headers["content-disposition"]


# ---------------------------------------------------------------------------- path safety


@pytest.mark.parametrize(
    "path",
    [
        "/opds/book/../../yomiflow.db",
        "/opds/book/..%2F..%2Fyomiflow.db",
        "/opds/book/%2Fetc%2Fpasswd.epub",
        "/opds/book/0123456789abcdef.epub",  # well-formed id that names nothing
        "/opds/book/notes.txt.epub",
        "/opds/cover/../../yomiflow.db",
        "/out/ghi%20chú.epub",
        "/api/v1/health",
        "/api/v1/volumes",
        "/docs",
        "/openapi.json",
    ],
)
def test_only_listed_books_are_reachable(client: StarletteClient, path: str) -> None:
    reply = client.get(path, headers=_auth())
    assert reply.status_code == 404, path


def test_files_outside_out_are_never_listed(tmp_path: Path, out: Path) -> None:
    secret = build_epub(tmp_path / "data" / "books" / "source.epub", CHAPTERS, title="Bản gốc")
    try:
        (out / "link.epub").symlink_to(secret)
    except OSError:
        pytest.skip("no symlinks on this system")
    names = [b.path.name for b in opds.scan_books(out)]
    assert "source.epub" not in names and "link.epub" not in names
    assert len(names) == 4


def test_only_get_is_allowed(client: StarletteClient) -> None:
    assert client.post("/opds", headers=_auth()).status_code == 405
    assert client.delete("/opds/all", headers=_auth()).status_code == 405
    assert client.head("/opds", headers=_auth()).status_code == 200


def test_a_missing_out_folder_is_an_empty_catalog(tmp_path: Path) -> None:
    app = opds.create_opds_app(tmp_path / "nope", PIN)
    feed = _feed(StarletteClient(app, base_url="http://lan"), "/opds/all")
    assert _entries(feed) == []


# ---------------------------------------------------------------------------- auth


def test_every_route_needs_the_pin(client: StarletteClient) -> None:
    for path in ("/", "/opds", "/opds/all", "/opds/book/0123456789abcdef.epub"):
        reply = client.get(path, follow_redirects=False)
        assert reply.status_code == 401, path
        assert reply.headers["www-authenticate"].startswith('Basic realm="YomiFlow"')
        assert reply.headers["x-content-type-options"] == "nosniff"
    assert client.get("/", headers=_auth(), follow_redirects=False).status_code == 302


def test_the_pin_comes_before_any_route_method_or_404(client: StarletteClient, out: Path) -> None:
    """Nothing, not even whether a path or method exists, is answered before the PIN."""
    book_id = opds.scan_books(out)[0].id
    for method, path in [
        ("HEAD", "/opds"),
        ("HEAD", f"/opds/book/{book_id}.epub"),
        ("GET", f"/opds/cover/{book_id}"),
        ("GET", "/nope"),
        ("POST", "/opds"),
        ("OPTIONS", "/opds"),
        ("PUT", f"/opds/book/{book_id}.epub"),
    ]:
        reply = client.request(method, path)
        assert reply.status_code == 401, (method, path)
        assert reply.headers["cache-control"] == "no-store"
        assert "access-control-allow-origin" not in reply.headers
    assert client.head(f"/opds/book/{book_id}.epub", headers=_auth()).status_code == 200


def test_the_lockout_table_stays_bounded() -> None:
    """A LAN host cycling through many source addresses must not grow memory without end."""
    clock = Clock()
    lockout = opds.Lockout(clock)
    for n in range(opds.MAX_TRACKED * 2):
        address = f"10.{n >> 16 & 255}.{n >> 8 & 255}.{n & 255}"
        for _ in range(opds.MAX_FAILURES if n % 2 else 1):
            lockout.failed(address)
    assert len(lockout._failures) <= opds.MAX_TRACKED
    assert len(lockout._locked) <= opds.MAX_TRACKED


@pytest.mark.parametrize(
    "header",
    [
        _auth(pin="wrongpin")["Authorization"],
        _auth(user="admin")["Authorization"],
        _auth(pin=PIN + "x")["Authorization"],
        "Basic !!!notbase64",
        "Basic " + base64.b64encode(PIN.encode()).decode(),  # no "user:" part
        "Bearer " + "t" * 64,  # the API's token means nothing here
    ],
)
def test_wrong_credentials_are_refused(client: StarletteClient, header: str) -> None:
    assert client.get("/opds", headers={"Authorization": header}).status_code == 401


def test_pin_ignores_case(client: StarletteClient) -> None:
    assert client.get("/opds", headers=_auth(pin=PIN.upper())).status_code == 200


def test_repeated_wrong_pins_lock_that_address_out(client: StarletteClient, clock: Clock) -> None:
    for _ in range(opds.MAX_FAILURES - 1):
        assert client.get("/opds", headers=_auth(pin="wrongpin")).status_code == 401
    locked = client.get("/opds", headers=_auth(pin="wrongpin"))
    assert locked.status_code == 429
    assert int(locked.headers["retry-after"]) == int(opds.LOCKOUT_S)
    # Even the right PIN waits out the lockout: guessing must not continue meanwhile.
    assert client.get("/opds", headers=_auth()).status_code == 429
    clock.now += opds.LOCKOUT_S + 1
    assert client.get("/opds", headers=_auth()).status_code == 200


def test_lockout_is_per_address_and_forgets_old_failures() -> None:
    clock = Clock()
    lockout = opds.Lockout(clock)
    for _ in range(opds.MAX_FAILURES - 1):
        lockout.failed("10.0.0.2")
    assert lockout.locked_for("10.0.0.2") == 0
    clock.now += opds.FAILURE_WINDOW_S + 1
    lockout.failed("10.0.0.2")  # the earlier ones fell out of the window
    assert lockout.locked_for("10.0.0.2") == 0
    for _ in range(opds.MAX_FAILURES):
        lockout.failed("10.0.0.3")
    assert lockout.locked_for("10.0.0.3") > 0
    assert lockout.locked_for("10.0.0.2") == 0


def test_requests_without_credentials_do_not_count(client: StarletteClient) -> None:
    for _ in range(opds.MAX_FAILURES * 2):
        assert client.get("/opds").status_code == 401
    assert client.get("/opds", headers=_auth()).status_code == 200


def test_new_pins_use_the_unambiguous_alphabet() -> None:
    pins = {opds.new_pin() for _ in range(50)}
    assert len(pins) == 50
    for pin in pins:
        assert len(pin) == opds.PIN_LENGTH and set(pin) <= set(opds.PIN_ALPHABET)
    assert not set("0o1li") & set(opds.PIN_ALPHABET)


# ---------------------------------------------------------------------------- lifecycle


def _http(port: int, path: str, headers: dict[str, str]) -> tuple[int, bytes]:
    # No proxy: the test talks to its own listener on this machine.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers)
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


@pytest.fixture
def api(out: Path) -> Iterator[TestClient]:
    settings = Settings(data_dir=out.parent).model_copy(update={"opds_port": 0})
    app = create_app(settings)
    with TestClient(app, base_url="http://localhost") as client:
        yield client
    app.state.opds_share.stop()


def test_sharing_starts_and_stops_through_the_api(api: TestClient) -> None:
    off = api.get("/api/v1/sharing/opds").json()
    assert off == {"running": False, "urls": [], "port": 0, "user": "yomiflow", "pin": None}
    on = api.post("/api/v1/sharing/opds").json()
    assert on["running"] is True and on["port"] > 0
    pin = on["pin"]
    assert len(pin) == opds.PIN_LENGTH
    assert all(url.endswith(f":{on['port']}/opds") for url in on["urls"])
    assert not any("127.0.0.1" in url for url in on["urls"])
    # A second press returns the running share: the PIN typed into the reader stays valid.
    assert api.post("/api/v1/sharing/opds").json()["pin"] == pin
    assert api.get("/api/v1/sharing/opds").json() == on

    port = on["port"]
    status, body = _http(port, "/opds/all", _auth(pin=pin))
    assert status == 200 and b"Gi\xc3\xb3 \xc4\x91\xe1\xba\xa7u m\xc3\xb9a" in body
    assert _http(port, "/opds", {})[0] == 401
    # The API is not mounted on the LAN listener, with or without its credentials.
    assert _http(port, "/api/v1/health", _auth(pin=pin))[0] == 404
    assert _http(port, "/api/v1/sharing/opds", _auth(pin=pin))[0] == 404

    stopped = api.delete("/api/v1/sharing/opds").json()
    assert stopped["running"] is False and stopped["pin"] is None
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
    # Turned on again: a fresh PIN, the old one no longer opens anything.
    again = api.post("/api/v1/sharing/opds").json()
    assert again["running"] and again["pin"] != pin
    assert _http(again["port"], "/opds", _auth(pin=pin))[0] == 401
    api.delete("/api/v1/sharing/opds")


def test_a_device_that_hoards_connections_does_not_lock_the_reader_out(out: Path) -> None:
    """32 open connections that never asked for anything made every reader on the network get a
    503, without knowing the PIN."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.2", 0))  # the hoarder; the reader below is 127.0.0.1
    except OSError:
        pytest.skip("this system has one loopback address (macOS)")
    share = opds.OpdsShare(out, 0)
    view = share.start()
    hoard: list[socket.socket] = []
    try:
        for _ in range(60):
            conn = socket.create_connection(
                ("127.0.0.1", view.port), timeout=5, source_address=("127.0.0.2", 0)
            )
            hoard.append(conn)
        assert view.pin is not None
        status, body = _http(view.port, "/opds/all", _auth(pin=view.pin))
        assert status == 200 and b"<entry>" in body
        # The hoarder holds a few connections at most; the others were closed on arrival.
        closed = 0
        for conn in hoard:
            conn.settimeout(0.2)
            try:
                closed += conn.recv(1) == b""
            except ConnectionResetError:
                closed += 1
            except TimeoutError:
                pass
        assert closed == 60 - opds.MAX_PER_CLIENT
    finally:
        for conn in hoard:
            conn.close()
        share.stop()


def test_a_connection_that_asks_for_nothing_is_closed(
    out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(opds, "REQUEST_TIMEOUT_S", 0.2)
    share = opds.OpdsShare(out, 0)
    port = share.start().port
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(b"GET /opds HTTP/1.1\r\nHost: lan\r\n")  # never finished
            assert conn.recv(4096) == b""
    finally:
        share.stop()


def test_a_websocket_upgrade_is_plain_http_that_needs_the_pin(out: Path) -> None:
    """No WebSocket stack on the LAN port: an Upgrade request meets the same 401 as any other,
    instead of reaching a handshake parser before the PIN is checked."""
    share = opds.OpdsShare(out, 0)
    port = share.start().port
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(
                b"GET /opds HTTP/1.1\r\nHost: lan\r\nConnection: Upgrade\r\n"
                b"Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n"
            )
            status_line = conn.recv(4096).split(b"\r\n", 1)[0]
    finally:
        share.stop()
    assert status_line == b"HTTP/1.1 401 Unauthorized"


def test_a_busy_port_is_a_coded_409(out: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        settings = Settings(data_dir=out.parent).model_copy(update={"opds_port": port})
        client = TestClient(create_app(settings), base_url="http://localhost")
        reply = client.post("/api/v1/sharing/opds")
        assert reply.status_code == 409
        assert reply.json()["code"] == "opds_port_busy"
        assert reply.json()["params"] == {"port": port}
        assert client.get("/api/v1/sharing/opds").json()["running"] is False


def test_sharing_routes_need_the_api_token(out: Path) -> None:
    settings = Settings(data_dir=out.parent).model_copy(update={"opds_port": 0})
    client = TestClient(create_app(settings, access_token="t" * 64), base_url="http://localhost")
    assert client.post("/api/v1/sharing/opds").status_code == 401
    assert client.get("/api/v1/sharing/opds").status_code == 401
    assert client.delete("/api/v1/sharing/opds").status_code == 401


def test_non_busy_sharing_error_returns_503(out: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings(data_dir=out.parent).model_copy(update={"opds_port": 0})
    app = create_app(settings)

    def boom() -> opds.SharingView:
        raise coded(opds.SharingError("fail"), "opds_start_failed", port=0, reason="stopped")

    monkeypatch.setattr(app.state.opds_share, "start", boom)
    client = TestClient(app, base_url="http://localhost")
    reply = client.post("/api/v1/sharing/opds")
    assert reply.status_code == 503 and reply.json()["code"] == "opds_start_failed"


def test_busy_port_error_from_the_share_object(out: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen(1)
        share = opds.OpdsShare(out, taken.getsockname()[1])
        with pytest.raises(opds.SharingError) as err:
            share.start()
        assert code_of(err.value) == ("opds_port_busy", {"port": taken.getsockname()[1]})
        assert "đang bận" in str(err.value)


def test_lan_addresses_leave_out_loopback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "gethostname", lambda: "box")

    def fake_lookup(*_args: object, **_kw: object) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET, 0, 0, "", ("127.0.1.1", 0)),
            (socket.AF_INET, 0, 0, "", ("169.254.3.4", 0)),
            (socket.AF_INET, 0, 0, "", ("8.8.4.4", 0)),
            (socket.AF_INET, 0, 0, "", ("192.168.1.20", 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_lookup)
    found = opds.lan_addresses()
    assert "127.0.1.1" not in found and "169.254.3.4" not in found
    assert found.index("192.168.1.20") < found.index("8.8.4.4")  # private first


def test_the_address_on_the_default_route_comes_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Docker, VPN and VM adapters also have private addresses; the one the computer routes
    through (its Wi-Fi, usually) is the one the phone can reach, so it is listed first."""

    class Probe:
        def __init__(self, *_args: object) -> None: ...
        def __enter__(self) -> Probe:
            return self

        def __exit__(self, *_exc: object) -> None: ...
        def connect(self, _addr: object) -> None: ...
        def getsockname(self) -> tuple[str, int]:
            return ("192.168.1.20", 50000)

    monkeypatch.setattr(socket, "socket", Probe)
    monkeypatch.setattr(socket, "gethostname", lambda: "box")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *_a, **_k: [
            (socket.AF_INET, 0, 0, "", ("172.17.0.1", 0)),
            (socket.AF_INET, 0, 0, "", ("10.8.0.2", 0)),
            (socket.AF_INET, 0, 0, "", ("192.168.1.20", 0)),
        ],
    )
    assert opds.lan_addresses() == ["192.168.1.20", "172.17.0.1", "10.8.0.2"]


def test_opds_port_is_a_run_key(tmp_path: Path) -> None:
    assert Settings.from_config({"run": {"opds_port": 9000}}).opds_port == 9000
    assert Settings().opds_port == opds.DEFAULT_PORT
    with pytest.raises(ConfigError):
        Settings.from_config({"run": {"opds_port": 80}})


def test_cli_share_prints_address_user_and_pin(
    out: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupt(_self: opds.OpdsShare) -> opds.SharingView:
        raise KeyboardInterrupt  # the user pressing Ctrl+C while the share runs

    monkeypatch.setattr(opds.OpdsShare, "status", interrupt)
    monkeypatch.setattr(opds, "lan_addresses", lambda: ["192.168.1.20"])
    code = cli.main(["--data-dir", str(out.parent), "share", "--port", "0"])
    captured = capsys.readouterr()
    assert code == 0
    assert "Tên đăng nhập: yomiflow" in captured.out
    assert "Mã PIN: " in captured.out
    assert "http://192.168.1.20:" in captured.out and "/opds" in captured.out
    assert "cảnh báo: ai cùng mạng Wi-Fi" in captured.err
    assert "không mã hóa" in captured.err  # plain HTTP: the PIN can be read off the air
    assert "đã dừng chia sẻ" in captured.err


def test_browser_downloads_share_the_catalog_guard(client: StarletteClient, out: Path) -> None:
    build_epub(out / "unsafe.epub", CHAPTERS, title="&lt;script&gt;alert(1)&lt;/script&gt;")
    assert client.get("/books").status_code == 401
    page = client.get("/books", headers=_auth())
    assert page.status_code == 200 and "text/html" in page.headers["content-type"]
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text
    assert "no-store" in page.headers["cache-control"]
    assert "sandbox allow-downloads" in page.headers["content-security-policy"]
    links = [a.get("href", "") for a in etree.HTML(page.content).iter("a")]
    assert len(links) == 5
    for link in links:
        assert link.startswith("/opds/book/") and link.endswith(".epub")
        assert client.get(link).status_code == 401
        assert client.get(link, headers=_auth()).content.startswith(b"PK")
    assert client.get("/api/v1/volumes", headers=_auth()).status_code == 404
    assert client.post("/books", headers=_auth()).status_code == 405
    for _ in range(opds.MAX_FAILURES):
        client.get("/books", headers=_auth(pin="wrong"))
    assert client.get("/opds", headers=_auth()).status_code == 429
