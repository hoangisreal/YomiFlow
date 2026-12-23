"""Bilingual export: each English body paragraph above its Vietnamese translation."""

import json
import sqlite3
import zipfile
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lxml import etree
from support.epub_builder import Chapter, build_epub

from yomiflow.content.epub.bilingual import CSS_PATH, SRC_CLASS, pair_block
from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.markup import XHTML, XML_LANG, text_of
from yomiflow.content.epub.validate import validate_epub
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub

# Invented text only. A paragraph past SEGMENT_MAX_CHARS is cut into sentence runs.
LONG = " ".join(f"Lantern number {i} swayed above the road." for i in range(80))
CH1 = f"""<h1 id="c1">Chapter One</h1>
<p id="p1" class="body">The <em>quiet</em> morning came with <strong>bread</strong>.</p>
<p>The <ruby>Holy Sword<rp>(</rp><rt>Excalibar</rt><rp>)</rp></ruby> shone by the
<a href="ch02.xhtml#far">far gate</a>.</p>
<p>A spell<a epub:type="noteref" href="#fn1" id="ref1">1</a> was cast.</p>
<figure><p>A lantern by the road.</p></figure>
<blockquote><p>Words carved on a stone.</p></blockquote>
<ul><li>A list item stays single.</li></ul>
<p>Nobody translated this line.</p>
<p>{LONG}</p>
<aside epub:type="footnote" id="fn1"><p><a href="#ref1">1</a> An invented note.</p></aside>"""
CH2 = """<p class="chapter-title">Chapter Two</p>
<p id="far">The far gate opened.</p>"""
UNTRANSLATED = "Nobody translated this line."


def _volume(tmp_path: Path) -> tuple[sqlite3.Connection, int, Path]:
    epub = build_epub(
        tmp_path / "src.epub",
        [Chapter("ch01.xhtml", "Chapter One", CH1), Chapter("ch02.xhtml", "Chapter Two", CH2)],
    )
    books = tmp_path / "books"
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, epub, books_dir=books, series="Lantern Guild")
    for seg in repo.list_segments(conn, volume_id=vid):
        if seg.plain_text != UNTRANSLATED:
            repo.set_human_translation(conn, segment_id=seg.id, text="VI·" + seg.source_text)
    return conn, vid, books


def _body(book: EpubBook, name: str) -> etree._Element:
    body = book.document(f"OEBPS/Text/{name}").getroot().find(f"{XHTML}body")
    assert body is not None
    return body


def _blocks(body: etree._Element) -> list[etree._Element]:
    return [el for el in body.iter(f"{XHTML}p", f"{XHTML}h1", f"{XHTML}li")]


def _is_src(el: etree._Element) -> bool:
    return SRC_CLASS in (el.get("class") or "").split()


def _flat(el: etree._Element) -> str:
    return " ".join(text_of(el).split())


@pytest.fixture
def exported(tmp_path: Path) -> tuple[EpubBook, Path, int]:
    conn, vid, books = _volume(tmp_path)
    out = tmp_path / "bi.epub"
    report = export_volume(conn, vid, out, run_epubcheck=False, books_dir=books, bilingual=True)
    assert report.bilingual and not report.failed and not report.validation_warnings
    # p1, ruby, noteref, blockquote, long paragraph (one pair for its runs), far (notes stay VI)
    assert report.bilingual_pairs == 6
    return EpubBook.open(out), out, report.bilingual_pairs


def test_each_translated_paragraph_reads_english_then_vietnamese(
    exported: tuple[EpubBook, Path, int],
) -> None:
    book, out, pairs = exported
    assert validate_epub(out) == []
    body = _body(book, "ch01.xhtml")
    sources = [el for el in body.iter() if isinstance(el.tag, str) and _is_src(el)]
    assert len(sources) == pairs - 1  # the sixth is in ch02
    for src in sources:
        vi = src.getnext()
        assert vi is not None and vi.tag == src.tag and not _is_src(vi)
        assert _flat(vi).startswith("VI·") and "VI·" not in _flat(src)
        assert src.get("lang") == src.get(XML_LANG) == "en"
    first = _body(book, "ch01.xhtml").find(f"{XHTML}p")
    assert first is not None and _is_src(first) and _flat(first).startswith("The quiet morning")
    assert first.get("class") == f"body {SRC_CLASS}"  # the book's own class stays on both
    nxt = first.getnext()
    assert nxt is not None and nxt.get("class") == "body"
    # The long paragraph: one English <p> with its runs, then one Vietnamese <p>.
    long_src = next(s for s in sources if _flat(s).startswith("Lantern number 0"))
    assert len(long_src) > 1 and _flat(long_src) == " ".join(LONG.split())
    long_vi = long_src.getnext()
    assert long_vi is not None and _flat(long_vi).count("VI·") == len(long_src)


def test_ids_stay_unique_and_links_keep_working(exported: tuple[EpubBook, Path, int]) -> None:
    book, _out, _pairs = exported
    for name in ("ch01.xhtml", "ch02.xhtml"):
        body = _body(book, name)
        ids = Counter(
            el.get("id") for el in body.iter() if isinstance(el.tag, str) and el.get("id")
        )
        assert ids and max(ids.values()) == 1, ids
    body = _body(book, "ch01.xhtml")
    # Ids sit on the English copy, which comes first: a link lands at the start of the pair.
    for fid in ("p1", "ref1"):
        holder = body.find(f".//*[@id='{fid}']")
        assert holder is not None
        block = holder if holder.tag == f"{XHTML}p" else holder.getparent()
        assert block is not None and _is_src(block)
    refs = [a for a in body.iter(f"{XHTML}a") if a.get("href") == "#fn1"]
    assert len(refs) == 2  # the note opens from either language
    aside = body.find(f"{XHTML}aside")
    assert aside is not None and aside.get("id") == "fn1"
    note = aside.findall(f"{XHTML}p")
    assert [_is_src(p) for p in note] == [False]  # note blocks stay Vietnamese-only
    assert all(a.get("href") == "#ref1" for p in note for a in p.iter(f"{XHTML}a"))
    far = _body(book, "ch02.xhtml").find(".//*[@id='far']")
    assert far is not None and _is_src(far)


def test_inline_formatting_survives_in_both_copies(exported: tuple[EpubBook, Path, int]) -> None:
    book, _out, _pairs = exported
    body = _body(book, "ch01.xhtml")
    blocks = list(body.iterchildren(f"{XHTML}p"))
    for tag in ("em", "strong", "ruby", "a"):
        holders = [p for p in blocks if p.find(f".//{XHTML}{tag}") is not None]
        assert [_is_src(p) for p in holders][:2] == [True, False], tag
    rubies = [r for r in body.iter(f"{XHTML}rt")]
    assert [_flat(r) for r in rubies] == ["Excalibar", "Excalibar"]
    gates = [a for a in body.iter(f"{XHTML}a") if a.get("href") == "ch02.xhtml#far"]
    assert len(gates) == 2


def test_titles_captions_lists_and_untranslated_lines_stay_single(
    exported: tuple[EpubBook, Path, int],
) -> None:
    book, _out, _pairs = exported
    body = _body(book, "ch01.xhtml")
    texts = [_flat(el) for el in _blocks(body)]
    assert texts.count("VI·Chapter One") == 1 and "Chapter One" not in texts
    assert texts.count("VI·A lantern by the road.") == 1
    assert "A lantern by the road." not in texts
    assert texts.count("VI·A list item stays single.") == 1
    assert "A list item stays single." not in texts
    assert texts.count(UNTRANSLATED) == 1
    ch2 = [_flat(el) for el in _blocks(_body(book, "ch02.xhtml"))]
    # A paragraph styled as the chapter title (it repeats the TOC label) is a title.
    assert ch2 == ["VI·Chapter Two", "The far gate opened.", "VI·The far gate opened."]


def test_book_stays_vietnamese_with_its_nav_and_one_stylesheet(
    exported: tuple[EpubBook, Path, int],
) -> None:
    book, _out, _pairs = exported
    assert book.metadata("language") == ["vi"]
    nav = book.read_bytes("OEBPS/nav.xhtml").decode()
    assert "VI·Chapter One" in nav and SRC_CLASS not in nav and CSS_PATH not in nav
    css = [i for i in book.manifest.values() if i.path == f"OEBPS/{CSS_PATH}"]
    assert len(css) == 1 and css[0].media_type == "text/css"
    assert b".yf-src" in book.read_bytes(css[0].path)
    assert b"#555" in book.read_bytes(css[0].path)  # grey, not opacity: legible on e-ink
    for name in ("ch01.xhtml", "ch02.xhtml"):
        root = book.document(f"OEBPS/Text/{name}").getroot()
        assert root.get("lang") == "vi"
        head = root.find(f"{XHTML}head")
        assert head is not None
        links = [link.get("href") for link in head.iter(f"{XHTML}link")]
        assert links[-1] == f"../{CSS_PATH}" and links.count(f"../{CSS_PATH}") == 1


def test_plain_export_is_unchanged(tmp_path: Path, exported: tuple[EpubBook, Path, int]) -> None:
    conn, vid, books = _volume(tmp_path / "plain")
    out = tmp_path / "vi.epub"
    report = export_volume(conn, vid, out, run_epubcheck=False, books_dir=books)
    assert not report.bilingual and report.bilingual_pairs == 0
    book = EpubBook.open(out)
    # Two books to a library (Calibre, reading apps): the bilingual one has its own identity.
    assert book.unique_identifier() != exported[0].unique_identifier()
    assert all(not i.path.endswith(CSS_PATH) for i in book.manifest.values())
    raw = book.read_bytes("OEBPS/Text/ch01.xhtml").decode()
    assert SRC_CLASS not in raw and "The quiet" not in raw
    # Bilingual off writes exactly the plain export, whatever was exported before it.
    export_volume(
        conn, vid, tmp_path / "bi.epub", run_epubcheck=False, books_dir=books, bilingual=True
    )
    again = tmp_path / "vi2.epub"
    export_volume(conn, vid, again, run_epubcheck=False, books_dir=books, bilingual=False)
    assert again.read_bytes() == out.read_bytes()
    with zipfile.ZipFile(out) as plain, zipfile.ZipFile(tmp_path / "plain" / "src.epub") as src:
        assert plain.namelist() == src.namelist()


def test_untranslated_runs_of_a_long_paragraph_show_once(tmp_path: Path) -> None:
    # Only the first sentence run is translated (a failed or not yet translated second run).
    tail = 'The <em id="late">last</em> lantern went out.'
    epub = build_epub(
        tmp_path / "src.epub", [Chapter("ch01.xhtml", "Chapter One", f"<p>{LONG} {tail}</p>")]
    )
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="Lantern Guild")
    runs = repo.list_segments(conn, volume_id=vid)
    assert len(runs) > 1
    repo.set_human_translation(conn, segment_id=runs[0].id, text="VI·" + runs[0].source_text)
    out = tmp_path / "bi.epub"
    report = export_volume(
        conn, vid, out, run_epubcheck=False, books_dir=tmp_path / "books", bilingual=True
    )
    assert report.bilingual_pairs == 1 and report.untranslated == len(runs) - 1
    body = _body(EpubBook.open(out), "ch01.xhtml")
    src, vi = list(body.iterchildren(f"{XHTML}p"))
    assert _is_src(src) and not _is_src(vi)
    assert _flat(src).startswith("Lantern number 0") and _flat(vi).startswith("VI·Lantern")
    # The English run left untranslated is shown once, in the translated block, with its id.
    for words in ("Lantern number 79", "lantern went out"):
        assert words not in _flat(src) and words in _flat(vi)
    late = body.findall(".//*[@id='late']")
    assert len(late) == 1 and src not in late[0].iterancestors()


def test_pair_block_rules() -> None:
    x = XHTML
    root = etree.fromstring(
        f'<body xmlns="{x[1:-1]}" xmlns:epub="http://www.idpf.org/2007/ops">'
        '<p id="t">Title</p><p epub:type="footnote">Note</p><div>Text</div><li>Item</li>'
        "<p><span>One.</span> <span>Two.</span></p><div><span>Loose</span><p>Block</p></div>"
        "</body>"
    )
    p_title, p_note, div, li, split, loose_parent = list(root)
    assert pair_block(p_title, {"t"}) is None  # the TOC points at it: a styled title
    assert pair_block(p_title, set()) is p_title
    assert pair_block(p_note, set()) is None
    assert pair_block(div, set()) is div
    assert pair_block(li, set()) is None
    assert pair_block(split[0], set()) is split  # sentence runs pair as their paragraph
    assert pair_block(loose_parent[0], set()) is None  # loose text beside blocks


def test_a_picture_inside_a_paragraph_is_printed_once(tmp_path: Path) -> None:
    body = (
        '<p>The map <img src="a.png" id="map" alt=""/> hung there.</p>'
        '<p><a href="#x"><img src="b.png" alt=""/></a>A door <i>opened</i>.</p>'
    )
    epub = build_epub(tmp_path / "src.epub", [Chapter("ch01.xhtml", "One", body)])
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    for seg in repo.list_segments(conn, volume_id=vid):
        repo.set_human_translation(conn, segment_id=seg.id, text="VI·" + seg.source_text)
    out = tmp_path / "bi.epub"
    report = export_volume(conn, vid, out, run_epubcheck=False, bilingual=True)
    assert report.bilingual_pairs == 2 and report.validation_warnings == []
    paras = list(_body(EpubBook.open(out), "ch01.xhtml").iter(f"{XHTML}p"))
    assert [_is_src(p) for p in paras] == [True, False, True, False]
    assert [len(list(p.iter(f"{XHTML}img"))) for p in paras] == [0, 1, 0, 1]
    assert [_flat(p) for p in paras if _is_src(p)] == ["The map hung there.", "A door opened."]
    assert paras[1].find(f"{XHTML}img[@id='map']") is not None  # a link to it still lands
    assert paras[2].find(f"{XHTML}a") is None  # no empty link left behind


def test_a_very_long_series_name_still_makes_a_file(tmp_path: Path) -> None:
    # 80 Japanese letters are 240 bytes: with "- T01 (vi).epub" the name passed the 255 a file
    # system takes, and the export failed.
    names = [
        services.export_filename(
            "転生したら図書館の司書だった件について" * 5 + end, 1, bilingual=bi
        )
        for end in ("", "外伝")
        for bi in (False, True)
    ]
    assert len(set(names)) == 4  # two long names that start alike stay two files
    for name in names:
        # Room for " (12)" on a second copy in Downloads.
        assert len(name.encode()) <= 245 and " - T01 (vi)" in name and name.endswith(".epub")
        (tmp_path / name).write_bytes(b"x")
    assert services.export_filename("Ấ" * 60, 1).startswith("Ấ" * 60)  # 180 bytes: untouched


def test_filename_suffix() -> None:
    assert services.export_filename("Lantern Guild", 1) == "Lantern Guild - T01 (vi).epub"
    assert (
        services.export_filename("Lantern Guild", 1, bilingual=True)
        == "Lantern Guild - T01 (vi) (song ngữ).epub"
    )


def test_cli_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    epub = build_epub(tmp_path / "b.epub", [Chapter("ch01.xhtml", "Chapter One", CH1)])
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(epub), "--series", "Lantern Guild"]) == 0
    capsys.readouterr()
    out = tmp_path / "out"
    assert cli.main([*data, "--json", "export", "1", "--bilingual", "-o", str(out)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["data"]["bilingual"] is True
    assert [p.name for p in out.iterdir()] == ["Lantern Guild - T01 (vi) (song ngữ).epub"]
    # Nothing translated: every line stays once, in English.
    assert printed["data"]["bilingual_pairs"] == 0


def test_api_flag(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("ch01.xhtml", "Chapter One", CH1)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Lantern Guild")
        for seg in repo.list_segments(conn, volume_id=vid):
            repo.set_human_translation(conn, segment_id=seg.id, text="VI·" + seg.source_text)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    url = f"/api/v1/volumes/{vid}/export"
    names = client.get(url).json()  # what the page says before the first export
    r = client.post(url, json={"bilingual": True, "title": "Hội Đèn Lồng 1/2?"})
    assert r.status_code == 200, r.text
    assert Path(r.json()["report"]["output"]).name == names["file_name_bilingual"]
    assert names["file_name"] == "Lantern Guild - T01 (vi).epub"
    report = r.json()["report"]
    assert report["bilingual"] is True and report["bilingual_pairs"] == 6
    assert report["output"].endswith("Lantern Guild - T01 (vi) (song ngữ).epub")
    assert r.json()["downloadable"] is True
    plain = client.post(url, json={}).json()["report"]
    assert plain["bilingual"] is False and plain["output"].endswith("T01 (vi).epub")
    assert (
        client.post(f"/api/v1/volumes/{vid + 99}/export", json={"bilingual": True}).status_code
        == 404
    )


def test_toc_label_only_suppresses_matching_text_in_its_own_chapter(tmp_path: Path) -> None:
    epub = build_epub(
        tmp_path / "src.epub",
        [
            Chapter("ch01.xhtml", "Chapter One", "<p>Wait</p>"),
            Chapter("ch02.xhtml", "Wait", '<p class="chapter-title">Wait</p><p>Next.</p>'),
        ],
    )
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="Lantern Guild")
    for seg in repo.list_segments(conn, volume_id=vid):
        repo.set_human_translation(conn, segment_id=seg.id, text="VI·" + seg.source_text)
    out = tmp_path / "bi.epub"
    report = export_volume(
        conn, vid, out, run_epubcheck=False, books_dir=tmp_path / "books", bilingual=True
    )
    assert report.bilingual_pairs == 2  # prose "Wait" in ch01 and "Next." in ch02
    ch1 = [_flat(el) for el in _blocks(_body(EpubBook.open(out), "ch01.xhtml"))]
    assert ch1 == ["Wait", "VI·Wait"]


def test_source_lang_xml_id_and_failed_placeholder_edge_cases(tmp_path: Path) -> None:
    raw = build_epub(
        tmp_path / "raw.epub",
        [
            Chapter(
                "ch01.xhtml",
                "One",
                '<p xml:id="x1">Hello <em>there</em>.</p><p>Bad <em>markup</em>.</p>',
            )
        ],
    )
    epub = tmp_path / "ja.epub"
    with zipfile.ZipFile(raw) as src_zf, zipfile.ZipFile(epub, "w") as dst_zf:
        for info in src_zf.infolist():
            data = src_zf.read(info.filename)
            if info.filename.endswith(".opf"):
                data = data.replace(
                    b"<dc:language>en</dc:language>", b"<dc:language>ja</dc:language>"
                )
            dst_zf.writestr(info, data)
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, epub, books_dir=tmp_path / "books", series="Lantern Guild")
    segs = repo.list_segments(conn, volume_id=vid)
    repo.set_human_translation(conn, segment_id=segs[0].id, text="VI·" + segs[0].source_text)
    # Missing placeholder on the second paragraph: must fail cleanly with no orphan .yf-src.
    repo.set_human_translation(conn, segment_id=segs[1].id, text="VI broken")
    out = tmp_path / "bi.epub"
    report = export_volume(
        conn, vid, out, run_epubcheck=False, books_dir=tmp_path / "books", bilingual=True
    )
    assert report.bilingual_pairs == 1 and len(report.failed) == 1
    body = _body(EpubBook.open(out), "ch01.xhtml")
    src = next(el for el in body if _is_src(el))
    xml_id = "{http://www.w3.org/XML/1998/namespace}id"
    assert src.get("lang") == src.get(xml_id.replace("id", "lang")) == "ja"
    vi_el = src.getnext()
    assert src.get(xml_id) == "x1" and vi_el is not None and vi_el.get(xml_id) is None
    assert len([el for el in body if _is_src(el)]) == 1

    # Re-exporting an already bilingual EPUB refreshes the stylesheet without duplicating it.
    vid2 = import_epub(conn, out, books_dir=tmp_path / "books", series="Lantern Guild")
    out2 = tmp_path / "bi2.epub"
    for seg in repo.list_segments(conn, volume_id=vid2):
        repo.set_human_translation(conn, segment_id=seg.id, text="VI2·" + seg.source_text)
    export_volume(
        conn, vid2, out2, run_epubcheck=False, books_dir=tmp_path / "books", bilingual=True
    )
    book2 = EpubBook.open(out2)
    css = [i for i in book2.manifest.values() if i.path.endswith(CSS_PATH)]
    assert len(css) == 1


def test_bilingual_export_marks_dc_title_unless_explicit(tmp_path: Path) -> None:
    src = build_epub(
        tmp_path / "src.epub",
        [Chapter("ch01.xhtml", "One", "<p>Hello world.</p>")],
        title="Lantern Tale",
    )
    conn = connect(tmp_path / "state.db")
    vid = import_epub(conn, src, books_dir=tmp_path / "books", series="Lantern")
    seg = repo.list_segments(conn, volume_id=vid)[0]
    repo.set_human_translation(conn, segment_id=seg.id, text="Chào thế giới.")
    out = tmp_path / "bi.epub"
    export_volume(conn, vid, out, run_epubcheck=False, books_dir=tmp_path / "books", bilingual=True)
    assert EpubBook.open(out).title == "Lantern Tale (song ngữ)"
    # Re-exporting or already tagged title never doubles the suffix.
    out2 = tmp_path / "bi2.epub"
    export_volume(
        conn,
        vid,
        out2,
        run_epubcheck=False,
        books_dir=tmp_path / "books",
        bilingual=True,
        title="Custom Title",
    )
    assert EpubBook.open(out2).title == "Custom Title"
