"""Cover lookup for the desktop bookshelf: EPUB 3/2 markers, guide page, fallbacks, API."""

import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, Resource, build_epub

from yomiflow.content.epub.cover import find_cover, read_cover
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

PNG = b"\x89PNG\r\n\x1a\n" + b"fixture-cover" * 4
JPG = b"\xff\xd8\xff\xe0" + b"fixture-jpeg" * 4
CONTAINER = (
    '<?xml version="1.0"?><container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
    '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
    "</rootfiles></container>"
)
PAGE = (
    '<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" '
    'xmlns:xlink="http://www.w3.org/1999/xlink"><head><title>c</title></head><body>{}</body></html>'
)


def _epub(
    tmp_path: Path,
    *,
    manifest: str,
    metadata: str = "",
    guide: str = "",
    spine: str = '<itemref idref="p1"/>',
    files: dict[str, bytes],
) -> Path:
    opf = (
        '<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{metadata}</metadata>'
        f"<manifest>{manifest}</manifest><spine>{spine}</spine>{guide}</package>"
    )
    out = tmp_path / "b.epub"
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER)
        zf.writestr("OEBPS/content.opf", opf)
        for name, data in files.items():
            zf.writestr(f"OEBPS/{name}", data)
    return out


def _cover(path: Path) -> str | None:
    with zipfile.ZipFile(path) as zf:
        return find_cover(zf)


PAGE_ITEM = '<item id="p1" href="Text/p1.xhtml" media-type="application/xhtml+xml"/>'
TEXT_PAGE = PAGE.format("<p>Hello</p>").encode()


def test_epub3_cover_image_property_wins(tmp_path: Path) -> None:
    book = _epub(
        tmp_path,
        manifest=PAGE_ITEM
        + '<item id="a" href="Images/first.png" media-type="image/png"/>'
        + '<item id="b" href="Images/front.jpg" media-type="image/jpeg" properties="cover-image"/>',
        files={"Text/p1.xhtml": TEXT_PAGE, "Images/first.png": PNG, "Images/front.jpg": JPG},
    )
    assert _cover(book) == "OEBPS/Images/front.jpg"


def test_epub2_meta_cover(tmp_path: Path) -> None:
    book = _epub(
        tmp_path,
        metadata='<meta name="cover" content="img7"/>',
        manifest=PAGE_ITEM + '<item id="img7" href="i/x.png" media-type="image/png"/>',
        files={"Text/p1.xhtml": TEXT_PAGE, "i/x.png": PNG},
    )
    assert _cover(book) == "OEBPS/i/x.png"


def test_guide_cover_page_svg_image(tmp_path: Path) -> None:
    page = PAGE.format('<svg><image xlink:href="../Images/art.jpg"/></svg>').encode()
    book = _epub(
        tmp_path,
        manifest=PAGE_ITEM
        + '<item id="t" href="Text/title.xhtml" media-type="application/xhtml+xml"/>'
        + '<item id="i" href="Images/art.jpg" media-type="image/jpeg"/>',
        guide='<guide><reference type="cover" href="Text/title.xhtml"/></guide>',
        files={"Text/p1.xhtml": TEXT_PAGE, "Text/title.xhtml": page, "Images/art.jpg": JPG},
    )
    assert _cover(book) == "OEBPS/Images/art.jpg"


def test_first_spine_image_is_the_last_resort(tmp_path: Path) -> None:
    page = PAGE.format('<p><img src="../Images/p.png" alt=""/></p>').encode()
    book = _epub(
        tmp_path,
        manifest=PAGE_ITEM + '<item id="i" href="Images/p.png" media-type="image/png"/>',
        files={"Text/p1.xhtml": page, "Images/p.png": PNG},
    )
    assert _cover(book) == "OEBPS/Images/p.png"


@pytest.mark.parametrize(
    ("manifest", "files"),
    [
        (PAGE_ITEM, {"Text/p1.xhtml": TEXT_PAGE}),  # no image at all
        (  # an SVG cover is never served (it can carry script)
            PAGE_ITEM
            + '<item id="c" href="c.svg" media-type="image/svg+xml" properties="cover-image"/>',
            {"Text/p1.xhtml": TEXT_PAGE, "c.svg": b"<svg/>"},
        ),
        (  # declared in the manifest but missing from the zip
            PAGE_ITEM
            + '<item id="c" href="c.jpg" media-type="image/jpeg" properties="cover-image"/>',
            {"Text/p1.xhtml": TEXT_PAGE},
        ),
    ],
)
def test_no_usable_cover(tmp_path: Path, manifest: str, files: dict[str, bytes]) -> None:
    assert _cover(_epub(tmp_path, manifest=manifest, files=files)) is None


def test_cover_compressed_outside_ocf_is_refused(tmp_path: Path) -> None:
    # OCF allows only stored/deflate; lzma/bzip2 would also slip past the bounded reads.
    path = _epub(
        tmp_path,
        manifest='<item id="c" href="Images/cover.jpg" media-type="image/jpeg" '
        'properties="cover-image"/>',
        files={},
    )
    with zipfile.ZipFile(path, "a") as zf:
        zf.writestr("OEBPS/Images/cover.jpg", JPG, compress_type=zipfile.ZIP_LZMA)
    assert read_cover(path, "lzma") is None


def test_read_cover_survives_a_broken_file(tmp_path: Path) -> None:
    junk = tmp_path / "junk.epub"
    junk.write_bytes(b"not a zip")
    assert read_cover(junk, "x") is None
    assert read_cover(tmp_path / "missing.epub", "y") is None


def _client(tmp_path: Path, resources: list[Resource]) -> tuple[TestClient, int]:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "src.epub", [Chapter("c1.xhtml", "One", "<p>Hi.</p>")], resources=resources
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Cover")
    return TestClient(base_url="http://localhost", app=create_app(settings)), vid


def test_cover_route_serves_bytes_with_etag(tmp_path: Path) -> None:
    client, vid = _client(tmp_path, [Resource("Images/cover.jpg", "image/jpeg", JPG, "cover")])
    res = client.get(f"/api/v1/volumes/{vid}/cover")
    assert res.status_code == 200
    assert res.content == JPG
    assert res.headers["content-type"] == "image/jpeg"
    assert res.headers["cache-control"] == "private, max-age=86400"
    etag = res.headers["etag"]
    again = client.get(f"/api/v1/volumes/{vid}/cover", headers={"If-None-Match": etag})
    assert again.status_code == 304 and again.content == b""
    assert client.get(f"/api/v1/volumes/{vid + 99}/cover").status_code == 404


def test_cover_route_404_without_cover(tmp_path: Path) -> None:
    client, vid = _client(tmp_path, [])
    res = client.get(f"/api/v1/volumes/{vid}/cover")
    assert res.status_code == 404
    assert res.json() == {"detail": "cover"}


def test_a_moved_data_folder_keeps_covers_and_export(tmp_path: Path) -> None:
    # Volumes store the absolute path of the library's EPUB copy: after the data folder moved
    # (new disk, synced folder, renamed user) every cover vanished and every export failed.
    old_client, vid = _client(tmp_path, [Resource("Images/cover.jpg", "image/jpeg", JPG, "cover")])
    with old_client:
        pass  # run lifespan shutdown so jobs.lock is closed before Windows renames the dir
    (tmp_path / "data").rename(tmp_path / "moved")
    settings = Settings(data_dir=tmp_path / "moved").all_on("echo")
    with TestClient(base_url="http://localhost", app=create_app(settings)) as client:
        assert client.get(f"/api/v1/volumes/{vid}/cover").content == JPG
        row = next(v for v in client.get("/api/v1/volumes").json() if v["id"] == vid)
        assert row["has_cover"] is True
        report = services.export(settings, vid, tmp_path / "out.epub")
        assert Path(report.output).is_file()


def test_volume_list_carries_shelf_counts(tmp_path: Path) -> None:
    # ADR-0013: the shelf shows progress, issues, export and cover without a call per book.
    client, vid = _client(tmp_path, [Resource("Images/cover.jpg", "image/jpeg", JPG, "cover")])
    row = next(v for v in client.get("/api/v1/volumes").json() if v["id"] == vid)
    assert row["segments"] >= 1
    assert row["translated"] == 0
    assert row["open_issues"] == 0
    assert row["exported"] is False
    assert row["has_cover"] is True
    assert row["series_name"] == "Cover"


def test_volume_list_without_cover(tmp_path: Path) -> None:
    client, vid = _client(tmp_path, [])
    row = next(v for v in client.get("/api/v1/volumes").json() if v["id"] == vid)
    assert row["has_cover"] is False


def test_a_marker_that_leads_nowhere_falls_through_to_the_named_image(tmp_path: Path) -> None:
    # The guide names a page that is missing, then one that is not XML; neither may end the search.
    guide = (
        '<guide><reference type="cover" href="gone.xhtml"/>'
        '<reference type="cover" href="broken.xhtml"/></guide>'
    )
    book = _epub(
        tmp_path,
        metadata='<meta name="cover" content="nope"/>',
        manifest=PAGE_ITEM + '<item id="x" href="i/Cover-Art.png" media-type="image/png"/>',
        guide=guide,
        files={"Text/p1.xhtml": TEXT_PAGE, "broken.xhtml": b"\x00\x01", "i/Cover-Art.png": PNG},
    )
    assert _cover(book) == "OEBPS/i/Cover-Art.png"


@pytest.mark.parametrize(
    "entries",
    [
        {},  # a zip that is not a book
        {"META-INF/container.xml": "not xml"},
        {"META-INF/container.xml": CONTAINER},  # points to a package that is not there
        {"META-INF/container.xml": CONTAINER.replace("full-path", "path")},
        {"META-INF/container.xml": CONTAINER, "OEBPS/content.opf": "not xml"},
    ],
    ids=["empty", "container", "no-package", "no-path", "package"],
)
def test_a_damaged_package_has_no_cover(tmp_path: Path, entries: dict[str, str]) -> None:
    path = tmp_path / "b.epub"
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    assert _cover(path) is None
