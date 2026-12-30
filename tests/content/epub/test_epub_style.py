"""Tests for EPUB export styling, font subsetting, and custom font storage (ADR-0022)."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import cssselect2
import pytest
from lxml import etree
from support.epub_builder import VI_CHARS, Chapter, build_epub, build_font
from support.yf_helpers import fixture_volume

from yomiflow.content.epub.bilingual import SRC_CLASS
from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import StyleResolver, document_stylesheets
from yomiflow.content.epub.fonts import missing_vietnamese
from yomiflow.content.epub.style import (
    APPLE_OPTIONS_PATH,
    ExportStyle,
    apply_export_style,
    delete_custom_font,
    list_fonts,
    save_custom_font,
)
from yomiflow.content.epub.validate import validate_epub
from yomiflow.infra.store import repo
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.shared.errors import code_of
from yomiflow.usecases.library.export import export_volume

NOVEL = ExportStyle(
    font_preset="liberation-serif",
    font_apply_headings=False,
    subset_fonts=True,
    line_height=1.5,
    text_align="justify",
    text_indent_em=1.3,
    paragraph_gap_em=0.15,
    disable_hyphens=True,
)
MODERN = ExportStyle(
    font_preset="open-sans",
    font_apply_headings=True,
    subset_fonts=True,
    line_height=1.55,
    text_align="left",
    text_indent_em=0.0,
    paragraph_gap_em=0.55,
    disable_hyphens=True,
)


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
    report = apply_export_style(book, NOVEL)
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


def test_families_whose_names_make_one_folder_stay_apart(tmp_path: Path) -> None:
    def save(family: str) -> str:
        return save_custom_font(tmp_path, build_font("abc" + VI_CHARS, family=family), "f.ttf").id

    mincho, gothic = save("明朝"), save("ゴシック")
    assert mincho == "custom:custom-font" != gothic  # the id a library already has stays
    assert {(f.id, f.name) for f in list_fonts(tmp_path) if f.source == "custom"} == {
        (mincho, "明朝"),
        (gothic, "ゴシック"),
    }
    assert (save("明朝"), save("ゴシック")) == (mincho, gothic)
    delete_custom_font(tmp_path, mincho)
    assert save("ゴシック") == gothic  # not the folder that is free again
    assert save("Demo Book") == save("demo-book") == "custom:demo-book"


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
        style=MODERN,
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
        style=NOVEL,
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
    from yomiflow.content.epub.style import _escape_css_family

    escaped = _escape_css_family('Evil\n"Font"\rName\\Test')
    assert "\n" not in escaped and "\r" not in escaped
    assert '\\"Font\\"' in escaped
    assert "\\\\Test" in escaped

    book = EpubBook.open(_make_sample_epub(tmp_path))
    report = apply_export_style(book, ExportStyle(font_preset="custom:nonexistent"))
    assert report.font_family is None
    assert report.embedded_fonts == []
    assert any("không tìm thấy" in w for w in report.warnings)


# ---------------------------------------------------------------- the cascade on a real page
_FONT = '"Liberation Serif", serif'


def _computed(
    tmp_path: Path, body: str, css: str, style: ExportStyle, *, body_tag: str = "<body>"
) -> dict[str, dict[str, str | None]]:
    """Export-style a one-page book and return, per element id, the cascaded value of the
    properties the options set (own winner, else the nearest ancestor's when it inherits)."""
    src = build_epub(tmp_path / "s.epub", [Chapter("c.xhtml", "C", body)], css=css)
    book = EpubBook.open(src)
    path = "OEBPS/Text/c.xhtml"
    book.write_bytes(path, book.read_bytes(path).replace(b"<body>", body_tag.encode()))
    apply_export_style(book, style)
    book.save(tmp_path / "o.epub")
    assert validate_epub(tmp_path / "o.epub") == []
    tree = EpubBook.open(tmp_path / "o.epub").document(path)
    assert not [e for e in tree.getroot().iter() if "yf" in (e.get("style") or "")]
    resolver = StyleResolver(document_stylesheets(book, path, tree))
    declared = {
        w.etree_element: resolver.declared(w)
        for w in cssselect2.ElementWrapper.from_xml_root(tree).iter_subtree()
    }

    def value(el: etree._Element, prop: str) -> str | None:
        own = declared[el].get(prop)
        if own is not None and own != "inherit":
            return own
        parent = el.getparent()
        if own is None and prop.startswith("margin"):
            return None
        return value(parent, prop) if parent is not None else None

    props = ["font-family", "line-height", "text-align", "text-indent", "font-size", "hyphens"]
    props += ["margin-top", "margin-bottom", "margin-left"]
    return {i: {p: value(el, p) for p in props} for el in declared if (i := el.get("id"))}


def test_chosen_style_wins_over_the_books_paragraph_classes(tmp_path: Path) -> None:
    css = (
        '.calibre { font-family: "Foo"; line-height: 1.2; margin-left: 5pt; font-size: 1em }'
        ".wrap { line-height: 1.1; font-family: Bar }"
        '.calibre1 { text-indent: 0; line-height: 1.2; font-family: "Foo"; text-align: left;'
        " margin-top: 1em; margin-bottom: 1em; -webkit-hyphens: auto; hyphens: auto }"
        "div.wrap p.indent { text-indent: 2em; margin-bottom: 3em }"
    )
    body = (
        '<p id="a" class="calibre1">One.</p>'
        '<div class="wrap"><p id="b" class="indent">Two.</p><p id="c">Three.</p></div>'
        '<p id="d">Four.</p>'
    )
    style = NOVEL.model_copy(update={"font_size_pct": 110, "page_margin_pct": 4})
    got = _computed(tmp_path, body, css, style, body_tag='<body id="body" class="calibre">')
    for i in "abcd":
        assert got[i] == {
            "font-family": _FONT,
            "line-height": "1.5",
            "text-align": "justify",
            "text-indent": "1.3em",
            "font-size": "110%",
            "hyphens": "none",
            "margin-top": "0",
            "margin-bottom": "0.15em",
            "margin-left": None,
        }, i
    assert got["body"]["margin-left"] == "4%"


def test_absolute_paragraph_sizes_follow_the_chosen_size(tmp_path: Path) -> None:
    css = ".w { font-size: 12pt } .a { font-size: 16px } .rel { font-size: 0.8em }"
    body = '<div class="w"><p id="a" class="a">One.</p><p id="b" class="rel">Two.</p></div>'
    got = _computed(tmp_path, body, css, ExportStyle(font_size_pct=120))
    assert got["a"]["font-size"] == "120%"
    assert got["b"]["font-size"] == "0.8em"  # relative: scales with the page by itself


def test_centred_and_right_aligned_text_stays_as_in_the_book(tmp_path: Path) -> None:
    css = (
        ".center { text-align: center } .r { text-align: right } p.t { text-indent: 0 }"
        " p { margin-top: 2em; margin-bottom: 2em; text-indent: 1em }"
    )
    body = (
        '<div class="center"><p id="a" class="t">One.</p>'
        '<blockquote id="b"><p id="c">Two.</p></blockquote><p id="d" class="r">Three.</p></div>'
        '<p id="e" style="text-align: center">Four.</p><p id="f" align="right">Five.</p>'
        '<center><p id="g">Six.</p></center><p id="h">Seven.</p>'
        '<blockquote id="i">Eight.</blockquote>'
    )
    got = _computed(tmp_path, body, css, NOVEL)
    align = {i: got[i]["text-align"] for i in "abcdehi"}
    assert align == {
        **dict.fromkeys("abce", "center"),
        "d": "right",
        **dict.fromkeys("hi", "justify"),
    }
    assert got["f"]["text-align"] is None and got["g"]["text-align"] is None  # attributes decide
    assert got["a"]["text-indent"] == "0"
    for i in "cdefg":
        assert got[i]["text-indent"] == "1em" and got[i]["margin-top"] == "2em", i
        assert got[i]["font-family"] == _FONT, i
    assert got["h"]["text-indent"] == "1.3em"


def test_wrappers_and_inline_text_keep_the_books_own_font(tmp_path: Path) -> None:
    css = ".foo { font-family: Foo } .c { text-align: center }"
    body = (
        '<h2 id="h">T</h2><div class="foo"><p id="a">One <span id="b" class="foo">sign '
        '<i id="c">x</i></span></p><h3 id="d">Sub</h3></div>'
        '<p class="foo c" id="e">Sign <i id="f">y</i></p>'
        '<blockquote id="g"><h3 id="i">Letter</h3><p id="j">Two.</p></blockquote>'
    )
    got = _computed(tmp_path, body, css, NOVEL)
    fonts = {i: v["font-family"] for i, v in got.items()}
    assert fonts["a"] == fonts["j"] == _FONT
    assert [fonts[i] for i in "bcdef"] == ["Foo"] * 5
    assert fonts["h"] is None and fonts["i"] is None
    assert got["i"]["text-align"] is None and got["j"]["text-align"] == "justify"


@pytest.mark.parametrize("apply_headings", [False, True])
def test_headings_take_the_font_only_when_asked(tmp_path: Path, apply_headings: bool) -> None:
    css = ".own { font-family: Foo }"
    body = (
        '<h1 id="a">Title</h1><p id="b">One.</p><div>Loose <h2 id="c">Sub</h2>'
        '<ul><li id="d">Item</li><li><h3 id="e" class="own">In a list</h3><p id="f">Two.</p>'
        "</li></ul></div><pre id='g'>code</pre><div><div id='h' class='x'>Div text.</div></div>"
    )
    style = NOVEL.model_copy(update={"font_apply_headings": apply_headings})
    got = {i: v["font-family"] for i, v in _computed(tmp_path, body, css, style).items()}
    assert [got[i] for i in "bdfh"] == [_FONT] * 4
    assert [got[i] for i in "ace"] == ([_FONT] * 3 if apply_headings else [None, None, "Foo"])
    assert got["g"] == "monospace"


def test_pages_and_paragraphs_without_text_are_not_restyled(tmp_path: Path) -> None:
    css = ".cover { margin-left: 0 } .img { text-indent: 0 }"
    style = ExportStyle(page_margin_pct=5, text_indent_em=2)
    pic = '<p id="a" class="img"><img src="x.png" alt=""/></p>'
    got = _computed(tmp_path, pic, css, style, body_tag='<body id="body" class="cover">')
    assert got["body"]["margin-left"] == "0" and got["a"]["text-indent"] == "0"
    got = _computed(tmp_path, pic + '<p id="b">One.</p>', css, style)
    assert got["a"]["text-indent"] == "0" and got["b"]["text-indent"] == "2em"


def test_bilingual_copy_keeps_its_gap_under_a_preset(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    for row in repo.list_segments(conn, volume_id=vol):
        repo.set_human_translation(conn, segment_id=row.id, text=row.source_text)
    out = tmp_path / "bi.epub"
    report = export_volume(conn, vol, out, run_epubcheck=False, bilingual=True, style=NOVEL)
    assert report.bilingual_pairs and report.validation_warnings == []
    book = EpubBook.open(out)
    path = "OEBPS/Text/ch01.xhtml"
    tree = book.document(path)
    resolver = StyleResolver(document_stylesheets(book, path, tree))
    gaps = {
        (SRC_CLASS in (w.etree_element.get("class") or "").split()): resolver.declared(w)
        for w in cssselect2.ElementWrapper.from_xml_root(tree).iter_subtree()
        if "yf-para" in (w.etree_element.get("class") or "").split()
    }
    assert (gaps[True]["margin-top"], gaps[False]["margin-top"]) == ("0.6em", "0")
    assert gaps[True]["font-size"] == "0.85em"


def test_restyling_a_styled_export_adds_no_second_mark(tmp_path: Path) -> None:
    book = EpubBook.open(_make_sample_epub(tmp_path))
    pages = []
    for _ in range(2):
        apply_export_style(book, NOVEL)
        pages.append(etree.tostring(book.document("OEBPS/Text/ch1.xhtml")))
    assert pages[0] == pages[1]
