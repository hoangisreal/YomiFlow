"""Tests for EPUB export styling, font subsetting, and custom font storage (ADR-0022)."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import pytest
from support.epub_builder import VI_CHARS, Chapter, build_epub, build_font
from support.yf_helpers import fixture_volume

from yomiflow.epub.book import EpubBook, validate_epub
from yomiflow.epub.fonts import missing_vietnamese
from yomiflow.epub.style import (
    APPLE_OPTIONS_PATH,
    STYLE_PRESETS,
    ExportStyle,
    apply_export_style,
    delete_custom_font,
    list_fonts,
    save_custom_font,
)
from yomiflow.errors import code_of
from yomiflow.project import export_volume
from yomiflow.store.errors import NotFoundError


def _make_sample_epub(tmp_path: Path) -> Path:
    body = (
        "<h1>Chương Một</h1>"
        "<p>Sáng sớm, cô gái mở cửa sổ đón gió thu. <i>Thật dịu dàng.</i></p>"
        "<p><b>Cậu</b> đã chuẩn bị sẵn sàng chưa?</p>"
    )
    return build_epub(tmp_path / "book.epub", [Chapter("ch1.xhtml", "Chương Một", body)])


def test_builtin_fonts_cover_vietnamese_with_four_faces() -> None:
    builtins = {f.id: f for f in list_fonts(None)}
    assert "liberation-serif" in builtins
    assert "open-sans" in builtins
    for fid in ("liberation-serif", "open-sans"):
        fam = builtins[fid]
        assert fam.source == "builtin"
        assert fam.vietnamese_ok is True
        assert fam.missing_vi == []
        assert fam.woff2_warning is False
        assert {(face.weight, face.style) for face in fam.faces} == {
            (400, "normal"),
            (400, "italic"),
            (700, "normal"),
            (700, "italic"),
        }


def test_neutral_style_leaves_book_untouched(tmp_path: Path) -> None:
    src = _make_sample_epub(tmp_path)
    book = EpubBook.open(src)
    report = apply_export_style(book, ExportStyle())
    assert report.css_applied is False
    assert report.embedded_fonts == []
    assert not book.has(APPLE_OPTIONS_PATH)
    assert not book.has("OEBPS/yomiflow-style.css")


def test_novel_preset_embeds_subsetted_ttf_and_apple_options(tmp_path: Path) -> None:
    src = _make_sample_epub(tmp_path)
    book = EpubBook.open(src)
    report = apply_export_style(book, STYLE_PRESETS["novel"])
    assert report.css_applied is True
    assert report.font_family == "Liberation Serif"
    assert len(report.embedded_fonts) == 4
    assert report.subsetted is True
    assert report.bytes_after < report.bytes_before
    assert report.apple_options is True
    assert book.has(APPLE_OPTIONS_PATH)
    apple = book.read_bytes(APPLE_OPTIONS_PATH).decode("utf-8")
    assert "specified-fonts" in apple and ">true<" in apple

    css = book.read_bytes("OEBPS/yomiflow-style.css").decode("utf-8")
    assert "!important" not in css
    assert "color:" not in css and "background" not in css
    assert "line-height: 1.5;" in css
    assert "line-height: inherit;" in css
    assert "text-align: justify;" in css
    assert "text-indent: 1.3em;" in css
    assert "hyphens: none;" in css
    assert "@font-face" in css

    # Every subsetted embedded font still contains every Vietnamese letter.
    for fpath in report.embedded_fonts:
        assert missing_vietnamese(book.read_bytes(fpath)) == set()

    out = tmp_path / "styled.epub"
    book.save(out)
    assert validate_epub(out) == []

    # META-INF display options must not appear in the OPF manifest.
    with zipfile.ZipFile(out) as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        assert "com.apple.ibooks.display-options.xml" not in opf


def test_custom_font_upload_checks_vietnamese_and_groups_faces(tmp_path: Path) -> None:
    fonts_dir = tmp_path / "fonts"
    full_ttf = build_font("abcdefgABCDEFG " + VI_CHARS, family="DemoBook")
    info = save_custom_font(fonts_dir, full_ttf, "DemoBook-Regular.ttf")
    assert info.id == "custom:demobook"
    assert info.vietnamese_ok is True
    assert len(info.faces) == 1

    # Missing Vietnamese diacritics warns instead of silently dropping glyphs.
    partial_ttf = build_font("abcdefg ", family="PartialFont")
    partial = save_custom_font(fonts_dir, partial_ttf, "PartialFont.ttf")
    assert partial.vietnamese_ok is False
    assert partial.missing_vi

    listed = {f.id: f for f in list_fonts(fonts_dir)}
    assert "custom:demobook" in listed and "custom:partialfont" in listed

    # Apply the custom font to a book.
    book = EpubBook.open(_make_sample_epub(tmp_path))
    report = apply_export_style(
        book,
        ExportStyle(font_preset="custom:partialfont", subset_fonts=False, text_align="left"),
        fonts_dir=fonts_dir,
    )
    assert report.font_family == "PartialFont"
    assert any("thiếu" in w for w in report.warnings)

    delete_custom_font(fonts_dir, "custom:partialfont")
    with pytest.raises(NotFoundError):
        delete_custom_font(fonts_dir, "custom:partialfont")


def test_custom_font_rejects_bad_format_and_corrupt_bytes(tmp_path: Path) -> None:
    fonts_dir = tmp_path / "fonts"
    with pytest.raises(ValueError) as bad_ext:
        save_custom_font(fonts_dir, b"1234", "bad.txt")
    assert code_of(bad_ext.value) is not None
    assert code_of(bad_ext.value)[0] == "unsupported_font_format"  # type: ignore[index]

    with pytest.raises(Exception) as bad_ttf:
        save_custom_font(fonts_dir, b"not a real font", "broken.ttf")
    assert code_of(bad_ttf.value) is not None
    assert code_of(bad_ttf.value)[0] == "invalid_font"  # type: ignore[index]


def test_export_volume_with_style_passes_validation(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    out = tmp_path / "out.epub"
    report = export_volume(
        conn,
        vol,
        out,
        run_epubcheck=False,
        style=STYLE_PRESETS["modern"],
    )
    assert report.style is not None
    assert report.style.font_family == "Open Sans"
    assert report.style.css_applied is True
    assert report.validation_warnings == []
    assert validate_epub(out) == []


@pytest.mark.epubcheck
@pytest.mark.skipif(shutil.which("epubcheck") is None, reason="epubcheck not installed")
def test_styled_export_passes_real_epubcheck(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    out = tmp_path / "styled-check.epub"
    report = export_volume(
        conn,
        vol,
        out,
        run_epubcheck=True,
        style=STYLE_PRESETS["novel"],
    )
    assert report.validation_warnings == []
    assert report.epubcheck == "OK", report.epubcheck


def test_font_missing_over_20_vi_glyphs_keeps_exact_count(tmp_path: Path) -> None:
    fonts_dir = tmp_path / "fonts"
    partial_ttf = build_font("bc ", family="TinyFont")
    info = save_custom_font(fonts_dir, partial_ttf, "TinyFont.ttf")
    assert info.vietnamese_ok is False
    assert len(info.missing_vi) == len(VI_CHARS)
    listed = {f.id: f for f in list_fonts(fonts_dir)}
    assert len(listed["custom:tinyfont"].missing_vi) == len(VI_CHARS)


def test_escape_css_family_strips_newlines_and_missing_font_warns(tmp_path: Path) -> None:
    from yomiflow.epub.style import _escape_css_family

    escaped = _escape_css_family('Evil\n"Font"\rName\\Test')
    assert "\n" not in escaped and "\r" not in escaped
    assert '\\"Font\\"' in escaped
    assert "\\\\Test" in escaped

    book = EpubBook.open(_make_sample_epub(tmp_path))
    report = apply_export_style(book, ExportStyle(font_preset="custom:nonexistent"))
    assert report.font_family is None
    assert report.embedded_fonts == []
    assert any("không tìm thấy" in w for w in report.warnings)
