from pathlib import Path

import pytest
import tinycss2
from lxml import etree
from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    FOOTNOTE_BODY,
    Chapter,
    Resource,
    build_epub,
)

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import StyleResolver, clean_book, document_stylesheets
from yomiflow.content.epub.markup import XHTML, text_of

DOC = "OEBPS/Text/ch01.xhtml"


def _open(tmp_path: Path, body: str, css: str = CALIBRE_CSS) -> EpubBook:
    return EpubBook.open(
        build_epub(tmp_path / "s.epub", [Chapter("ch01.xhtml", "One", body)], css=css)
    )


def _style_of_text(book: EpubBook, needle: str) -> tuple[bool, bool]:
    """(italic, bold) of the innermost element whose own text contains ``needle``."""
    tree = book.document(DOC)
    computed = StyleResolver(document_stylesheets(book, DOC, tree)).compute(tree)
    for el, (style, _) in computed.items():
        if needle in (el.text or ""):
            return style.italic, style.bold
    raise AssertionError(needle)


def test_class_italic_survives_cleanup_and_soup_is_removed(tmp_path: Path) -> None:
    book = _open(tmp_path, CALIBRE_SOUP_BODY + "\n" + FOOTNOTE_BODY)
    report = clean_book(book)
    assert report.unwrapped >= 3
    assert report.inline_after < report.inline_before
    body = book.document(DOC).getroot().find(f"{XHTML}body")
    assert body is not None
    text_before = "She said, “Wait.”Nested upright again.A spell1 was cast."
    assert "".join(text_of(p) for p in body.iter(f"{XHTML}p")).startswith(text_before)
    assert not [s for s in body.iter(f"{XHTML}span") if s.get("class") == "s1"]
    assert _style_of_text(book, "Wait") == (True, False)
    assert _style_of_text(book, "upright") == (False, False)  # italic in italic -> upright
    assert _style_of_text(book, "Nested") == (True, False)
    noteref = next(body.iter(f"{XHTML}a"))
    assert noteref.get("{http://www.idpf.org/2007/ops}type") == "noteref"


def test_specificity_inheritance_and_ua_defaults(tmp_path: Path) -> None:
    css = "p span { font-style: italic } p span.x { font-style: normal } .b { font-weight: 700 }"
    body = '<p><span class="x">plain</span><span>slanted</span><em>em</em><b class="b">bo</b></p>'
    book = _open(tmp_path, body, css)
    assert _style_of_text(book, "plain") == (False, False)
    assert _style_of_text(book, "slanted") == (True, False)
    assert _style_of_text(book, "em") == (True, False)
    assert _style_of_text(book, "bo") == (False, True)


def test_uncertain_spans_are_kept(tmp_path: Path) -> None:
    css = ".big { font-size: 2em } .same { font-size: 1em }"
    body = (
        '<p><span class="big">Loud</span> and <span class="same">quiet</span>'
        ' and <span id="a">x</span></p>'
    )
    book = _open(tmp_path, body, css)
    report = clean_book(book)
    spans = [s.get("class") or s.get("id") for s in book.document(DOC).iter(f"{XHTML}span")]
    assert spans == ["big", "a"]
    assert report.kept_uncertain == 1


def test_adjacent_identical_spans_merge(tmp_path: Path) -> None:
    body = '<p>a<i class="k">one </i><i class="k">two</i> b</p>'
    book = _open(tmp_path, body, ".k { color: red }")
    report = clean_book(book)
    p = next(book.document(DOC).iter(f"{XHTML}p"))
    assert report.merged == 1
    assert etree.tostring(p, encoding="unicode").count("<i ") == 1
    assert text_of(p) == "aone two b"


# Google Docs export: every run wrapped in spans that restate default values (synthetic copy).
GDOCS_STYLE = (
    "background-color: transparent; font-family: inherit; font-style: normal; "
    "font-variant: normal; font-weight: 400; text-decoration: none; vertical-align: baseline; "
    "white-space: pre-wrap; white-space-collapse: preserve; font-variant-numeric: normal; "
    "font-variant-east-asian: normal; font-variant-alternates: normal; "
    "font-variant-position: normal"
)


def test_google_docs_default_spans_are_unwrapped(tmp_path: Path) -> None:
    body = (
        f'<p dir="ltr"><span><span style="{GDOCS_STYLE}">Plain run.</span></span>'
        f'<span style="{GDOCS_STYLE.replace("font-weight: 400", "font-weight: 700")}">Bold</span>'
        '<span style="background-color: yellow">marked</span></p>'
    )
    book = _open(tmp_path, body, "")
    clean_book(book)
    spans = book.document(DOC).getroot().findall(f".//{XHTML}span")
    # Only the bold run and the real highlight survive; the default-restating wrappers go.
    assert len(spans) == 2
    para = book.document(DOC).getroot().find(f".//{XHTML}p")
    assert para is not None
    assert text_of(para) == "Plain run.Boldmarked"


def _spans(book: EpubBook) -> set[str]:
    body = book.document(DOC).getroot().find(f"{XHTML}body")
    assert body is not None
    return {s.get("class") or "" for s in body.iter(f"{XHTML}span")}


def test_rules_inside_media_and_imports_count(tmp_path: Path) -> None:
    # An italic class defined only inside @media/@import was treated as meaningless and the
    # span unwrapped, losing the italics.
    css = (
        '@import url("more.css");\n'
        "@media screen { .it { font-style: italic } }\n"
        "@media print { .pr { font-style: italic } }\n"
        "@media (min-width: 40em) { .wide { font-weight: bold } }\n"
    )
    more = ".imp { font-weight: bold }"
    body = (
        '<p>a <span class="it">slanted</span> b <span class="imp">heavy</span> '
        'c <span class="pr">plain</span> d <span class="wide">maybe</span></p>'
    )
    src = build_epub(
        tmp_path / "s.epub",
        [Chapter("ch01.xhtml", "One", body)],
        css=css,
        resources=[Resource("Styles/more.css", "text/css", more.encode(), "more")],
    )
    book = EpubBook.open(src)
    assert _style_of_text(book, "slanted") == (True, False)
    assert _style_of_text(book, "heavy") == (False, True)
    clean_book(book)
    kept = _spans(book)
    assert {"it", "imp"} <= kept  # meaningful: they become placeholders
    assert "wide" in kept  # only applies on wide screens: uncertain, so kept
    assert "pr" not in kept  # print-only rule: meaningless on screen


def test_import_cycles_do_not_loop(tmp_path: Path) -> None:
    src = build_epub(
        tmp_path / "s.epub",
        [Chapter("ch01.xhtml", "One", '<p><span class="it">x</span></p>')],
        css='@import "a.css"; .it { font-style: italic }',
        resources=[Resource("Styles/a.css", "text/css", b'@import "style.css";', "a")],
    )
    book = EpubBook.open(src)
    assert _style_of_text(book, "x") == (True, False)


def test_a_stylesheet_is_parsed_once_for_the_whole_book(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed: list[str] = []
    parse = tinycss2.parse_stylesheet

    def counted(css: str, **kwargs: bool) -> list[tinycss2.ast.Node]:
        parsed.append(css)
        nodes: list[tinycss2.ast.Node] = parse(css, **kwargs)
        return nodes

    monkeypatch.setattr(tinycss2, "parse_stylesheet", counted)
    chapters = [Chapter(f"c{i}.xhtml", "C", '<p class="once">Text.</p>') for i in range(5)]
    css = ".once { font-style: italic }"
    clean_book(EpubBook.open(build_epub(tmp_path / "s.epub", chapters, css=css)))
    assert len(parsed) == 2  # for its rules, and for what it imports

    # A book with other rules under the same file names gets its own.
    other = EpubBook.open(build_epub(tmp_path / "t.epub", chapters, css=".once { color: red }"))
    doc = "OEBPS/Text/c0.xhtml"
    tree = other.document(doc)
    styles = StyleResolver(document_stylesheets(other, doc, tree)).compute(tree)
    assert not any(style.italic for style, _ in styles.values())
