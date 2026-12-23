"""Find the cover image of an EPUB for the desktop library's bookshelf (UI "Giấy & Mực").

Reads only container.xml, the OPF and at most one XHTML page straight from the zip, so a 200 MB
light novel with art is not loaded just to show its cover. Entries are looked up by exact name
and read in bounded chunks, like every other untrusted read in this package.
"""

from __future__ import annotations

import logging
import posixpath
import zipfile
from functools import lru_cache
from pathlib import Path

from lxml import etree

from yomiflow.content.epub.archive import _OCF_METHODS, read_entry
from yomiflow.content.epub.book import resolve_href
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import NS, parse_xml

logger = logging.getLogger(__name__)

# Raster only: an SVG cover can carry script, and the WebView shows the image from a blob URL.
COVER_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
MAX_COVER = 50 << 20  # same ceiling as one resource of the chapter preview
_MAX_PAGE = 2 << 20  # a cover page is a few hundred bytes; anything huge is not one
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"


def cover_type(path: str) -> str | None:
    """The media type of a raster cover entry, or None for anything else."""
    return COVER_TYPES.get(posixpath.splitext(path)[1].lower())


def _read(zf: zipfile.ZipFile, name: str, limit: int) -> bytes | None:
    try:
        info = zf.getinfo(name)
    except KeyError:
        return None
    # Same rule as the import check: OCF allows only stored/deflate, and other methods would
    # also slip past the bounded chunked read.
    if info.file_size > limit or info.compress_type not in _OCF_METHODS:
        return None
    return read_entry(zf, info)


def _raster(zf: zipfile.ZipFile, name: str) -> str | None:
    """``name`` if it is a raster image that really exists in the zip."""
    if cover_type(name) is None:
        return None
    try:
        zf.getinfo(name)
    except KeyError:
        return None
    return name


def _first_image(zf: zipfile.ZipFile, page: str) -> str | None:
    """The first <img src> or SVG <image xlink:href> of an XHTML page, as a zip entry name."""
    data = _read(zf, page, _MAX_PAGE)
    if data is None:
        return None
    try:
        root = parse_xml(data, name=page).getroot()
    except EpubError:
        return None
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        local = etree.QName(el).localname
        href = el.get("src") if local == "img" else el.get(_XLINK_HREF) or el.get("href")
        if local in {"img", "image"} and href:
            return _raster(zf, resolve_href(page, href))
    return None


def find_cover(zf: zipfile.ZipFile) -> str | None:
    """Zip entry name of the book's cover image, or None.

    Order: EPUB 3 ``cover-image`` property → EPUB 2 ``<meta name="cover">`` → the guide's cover
    page → a manifest image whose id or href says "cover" → the first image of the first spine
    page. The first hit that is a raster image present in the zip wins.
    """
    container = _read(zf, "META-INF/container.xml", _MAX_PAGE)
    if container is None:
        return None
    try:
        rootfile = parse_xml(container, name="container.xml").find(".//container:rootfile", NS)
        opf_path = rootfile.get("full-path") if rootfile is not None else None
        opf_data = _read(zf, opf_path, _MAX_PAGE) if opf_path else None
        if not opf_path or opf_data is None:
            return None
        opf = parse_xml(opf_data, name=opf_path)
    except EpubError:
        return None

    items = [
        (el.get("id", ""), resolve_href(opf_path, href), el.get("properties", "").split())
        for el in opf.iterfind(".//opf:manifest/opf:item", NS)
        if (href := el.get("href"))
    ]
    by_id = {item_id: path for item_id, path, _props in items}

    for _id, path, props in items:
        if "cover-image" in props and (hit := _raster(zf, path)):
            return hit
    meta = opf.find(".//opf:metadata/opf:meta[@name='cover']", NS)
    meta_ref = by_id.get(meta.get("content", "")) if meta is not None else None
    if meta_ref and (hit := _raster(zf, meta_ref)):
        return hit
    for ref_el in opf.iterfind(".//opf:guide/opf:reference", NS):
        if ref_el.get("type", "").lower() == "cover" and (href := ref_el.get("href")):
            guide_page = resolve_href(opf_path, href)
            if hit := (_raster(zf, guide_page) or _first_image(zf, guide_page)):
                return hit
    for item_id, path, _props in items:
        named = "cover" in item_id.lower() or "cover" in posixpath.basename(path).lower()
        if named and (hit := _raster(zf, path)):
            return hit
    first = opf.find(".//opf:spine/opf:itemref", NS)
    first_page = by_id.get(first.get("idref", "")) if first is not None else None
    return _first_image(zf, first_page) if first_page else None


@lru_cache(maxsize=256)
def _cover_entry(source: str, sha256: str) -> str | None:
    # Keyed by the book's hash as well as its path: a reimport replaces the file in place.
    del sha256
    try:
        with zipfile.ZipFile(source) as zf:
            return find_cover(zf)
    except (OSError, zipfile.BadZipFile) as exc:
        logger.info("no cover for %s: %s", source, exc)
        return None


def has_cover(source: str | Path, sha256: str) -> bool:
    """Whether the book has a usable raster cover (cached, so a shelf of books stays cheap)."""
    return _cover_entry(str(source), sha256) is not None


def read_cover(source: str | Path, sha256: str) -> tuple[bytes, str] | None:
    """The cover's bytes and media type, or None when the book has no usable raster cover."""
    entry = _cover_entry(str(source), sha256)
    if entry is None:
        return None
    try:
        with zipfile.ZipFile(source) as zf:
            data = _read(zf, entry, MAX_COVER)
    except OSError, zipfile.BadZipFile:
        return None
    kind = cover_type(entry)
    if data is None or kind is None:
        return None
    return data, kind
