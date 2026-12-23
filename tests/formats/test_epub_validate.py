"""Structural EPUB validation (epub/book.py:validate_epub) across valid and damaged archives."""

from __future__ import annotations

import zipfile
from pathlib import Path

from support.epub_builder import Chapter, build_epub

from yomiflow.content.epub.book import validate_epub


def test_validate_epub_passes_a_clean_book(tmp_path: Path) -> None:
    epub = build_epub(tmp_path / "good.epub", [Chapter("c1.xhtml", "One", "<p>Xin chào.</p>")])
    assert validate_epub(epub) == []


def test_validate_epub_catches_zip_structure_and_path_safety_problems(tmp_path: Path) -> None:
    # Non-zip
    not_zip = tmp_path / "bad.epub"
    not_zip.write_bytes(b"plain text")
    assert any("cannot open zip" in m for m in validate_epub(not_zip))

    # Empty zip
    empty = tmp_path / "empty.epub"
    with zipfile.ZipFile(empty, "w"):
        pass
    assert validate_epub(empty) == ["archive is empty"]

    # First entry not mimetype + unsafe path traversal entry
    wrong_first = tmp_path / "first.epub"
    with zipfile.ZipFile(wrong_first, "w") as zf:
        zf.writestr("other.txt", "x")
        zf.writestr("../escape.txt", "y")
    issues = validate_epub(wrong_first)
    assert any("expected 'mimetype'" in m for m in issues)
    assert any("unsafe zip entry path" in m for m in issues)

    # Compressed mimetype
    deflated = tmp_path / "deflated.epub"
    with zipfile.ZipFile(deflated, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_DEFLATED)
    assert any("uncompressed" in m for m in validate_epub(deflated))

    # Wrong mimetype content
    bad_mime = tmp_path / "mime.epub"
    with zipfile.ZipFile(bad_mime, "w") as zf:
        zf.writestr("mimetype", "text/plain", compress_type=zipfile.ZIP_STORED)
    assert any("not 'application/epub+zip'" in m for m in validate_epub(bad_mime))


def test_validate_epub_catches_broken_xml_and_leaked_placeholders(tmp_path: Path) -> None:
    # Leaked <t1> placeholder in visible text (written as escaped &lt;t1&gt;)
    leaked = build_epub(
        tmp_path / "leaked.epub",
        [Chapter("c1.xhtml", "One", "<p>Xin chào &lt;t1&gt;bạn&lt;/t1&gt;.</p>")],
    )
    assert any("leaked placeholder" in m for m in validate_epub(leaked))

    # Malformed XHTML inside spine document
    broken = tmp_path / "broken_xml.epub"
    base = build_epub(tmp_path / "base.epub", [Chapter("c1.xhtml", "One", "<p>Hi</p>")])
    with zipfile.ZipFile(base) as zin, zipfile.ZipFile(broken, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "OEBPS/Text/c1.xhtml":
                data = b"<html><body><p>unclosed"
            zout.writestr(info, data, compress_type=info.compress_type)
    assert any("broken XML" in m for m in validate_epub(broken))
