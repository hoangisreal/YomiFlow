import os
import stat
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from support.epub_builder import (
    FOOTNOTE_BODY,
    RUBY_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    Resource,
    build_epub,
)

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import XML_LANG, parse_xml, text_of


def _book(tmp_path: Path) -> Path:
    return build_epub(
        tmp_path / "in.epub",
        [
            Chapter("ch01.xhtml", "One", SCENE_BREAK_BODY),
            Chapter("ch02.xhtml", "Two", FOOTNOTE_BODY + "\n" + RUBY_BODY),
        ],
        resources=[Resource("Images/cover.png", "image/png", b"\x89PNG fake", "cover")],
    )


def test_reads_opf_spine_and_toc(tmp_path: Path) -> None:
    book = EpubBook.open(_book(tmp_path))
    assert book.opf_path == "OEBPS/content.opf"
    assert book.title == "Fixture Book"
    assert [i.path for i in book.spine_documents()] == [
        "OEBPS/Text/ch01.xhtml",
        "OEBPS/Text/ch02.xhtml",
    ]
    toc = book.toc()
    assert [(t.label, t.path) for t in toc] == [
        ("One", "OEBPS/Text/ch01.xhtml"),
        ("Two", "OEBPS/Text/ch02.xhtml"),
    ]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_saved_book_follows_the_umask_like_any_new_file(tmp_path: Path) -> None:
    # Audit 2026-12-13: mkstemp's 0600 made exports unreadable from a shared folder / NAS.
    old = os.umask(0o022)
    try:
        out = EpubBook.open(_book(tmp_path)).save(tmp_path / "shared" / "out.epub")
    finally:
        os.umask(old)
    assert stat.S_IMODE(out.stat().st_mode) == 0o644


def test_round_trip_without_changes_is_identical(tmp_path: Path) -> None:
    src = _book(tmp_path)
    book = EpubBook.open(src)
    for item in book.spine_documents():
        book.document(item.path)  # parsed docs get re-serialized: must stay equivalent
    out = book.save(tmp_path / "out.epub")
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(out) as b:
        assert a.namelist() == b.namelist()
        assert b.infolist()[0].filename == "mimetype"
        assert b.infolist()[0].compress_type == zipfile.ZIP_STORED
        for name in a.namelist():
            if name.endswith(".xhtml") and "Text/" in name:
                ca = etree.tostring(parse_xml(a.read(name)), method="c14n")
                cb = etree.tostring(parse_xml(b.read(name)), method="c14n")
                assert ca == cb, name
            else:
                assert a.read(name) == b.read(name), name


def test_set_language_updates_docs_and_opf(tmp_path: Path) -> None:
    book = EpubBook.open(_book(tmp_path))
    book.set_language("vi")
    out = EpubBook.open(book.save(tmp_path / "vi.epub"))
    assert out.metadata("language") == ["vi"]
    for item in out.spine_documents():
        root = out.document(item.path).getroot()
        assert root.get("lang") == "vi"
        assert root.get(XML_LANG) == "vi"
    assert "<!DOCTYPE html>" in out.read_bytes("OEBPS/Text/ch01.xhtml").decode()


def test_remove_item_drops_entry_and_manifest(tmp_path: Path) -> None:
    book = EpubBook.open(_book(tmp_path))
    book.remove_item("cover")
    out = EpubBook.open(book.save(tmp_path / "out.epub"))
    assert "cover" not in out.manifest
    assert not out.has("OEBPS/Images/cover.png")


def test_named_html_entities_are_parsed() -> None:
    tree = parse_xml(b'<html xmlns="http://www.w3.org/1999/xhtml"><p>a&nbsp;b&amp;c</p></html>')
    assert text_of(tree.getroot()) == "a\u00a0b&c"


def test_not_a_zip_raises(tmp_path: Path) -> None:
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"nope")
    with pytest.raises(EpubError):
        EpubBook.open(bad)


_DOC = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>{}</body></html>'
)


@pytest.mark.parametrize(
    "body",
    [
        # Google Docs exports: stray end tags in the middle of a chapter.
        "<p>First.</span></span></p><p>Second <span>run</span>.</p><p>Third.</p>",
        "<div><p>First.</p></div></div><p>Second run.</p><p>Third.</p>",
        # Unclosed elements before a parent's end tag.
        "<div><p>First.<br><p>Second run.</div><p>Third.</p>",
    ],
)
def test_malformed_xhtml_is_repaired_without_losing_text(body: str) -> None:
    tree = parse_xml(_DOC.format(body).encode(), name="bad.xhtml")
    text = text_of(tree.getroot())
    for words in ("First.", "Second", "run", "Third."):
        assert words in text
    assert tree.getroot().tag == "{http://www.w3.org/1999/xhtml}html"


@pytest.mark.parametrize(
    "void",
    [
        "<br>",
        '<img src="a.png" alt="">',
        "<hr>",
        '<meta name="x" content="y">',
        '<link rel="x" href="y">',
        "<input>",
        "<wbr>",
        "<BR>",
    ],
)
def test_unclosed_html_void_elements_stay_empty(void: str) -> None:
    # An unclosed void element used to swallow every sibling up to its parent's end tag.
    body = f"<p>A</p>{void}<p>B</p><p>C{void}D</p>"
    root = parse_xml(_DOC.format(body).encode(), name="void.xhtml").getroot()
    body_el = root.find("{http://www.w3.org/1999/xhtml}body")
    assert body_el is not None
    paras = body_el.findall(".//{http://www.w3.org/1999/xhtml}p")
    assert [text_of(p) for p in paras] == ["A", "B", "CD"]
    for el in body_el.iter():
        if el.tag.split("}")[-1].lower() not in {"body", "p"}:
            assert len(el) == 0 and not el.text, f"{el.tag} must stay empty"


def test_a_bare_ampersand_and_unclosed_paragraphs_are_repaired() -> None:
    # Test report 2026-12-15: recover mode dropped a lone "&" and nested <p> inside <p>.
    body = "<p>Tom & Jerry ran<p>Next <span>one &amp; two<p>Last &#233;"
    root = parse_xml(_DOC.format(body).encode(), name="amp.xhtml").getroot()
    paras = root.findall(".//{http://www.w3.org/1999/xhtml}p")
    assert [text_of(p) for p in paras] == ["Tom & Jerry ran", "Next one & two", "Last é"]
    assert all(p.find("{http://www.w3.org/1999/xhtml}p") is None for p in paras)


def test_stray_void_end_tag_is_dropped() -> None:
    body = "<p>a<br></br>b</p><p>c</br>d<br></p>"
    root = parse_xml(_DOC.format(body).encode(), name="void.xhtml").getroot()
    paras = root.findall(".//{http://www.w3.org/1999/xhtml}p")
    assert [text_of(p) for p in paras] == ["ab", "cd"]
    assert all(len(br) == 0 for br in root.iter("{http://www.w3.org/1999/xhtml}br"))


def test_void_rule_does_not_apply_to_non_html_xml() -> None:
    # OPF <meta> carries text (EPUB 3 refines); only XHTML gets HTML void semantics.
    opf = (
        '<package xmlns="http://www.idpf.org/2007/opf"><metadata>'
        '<meta property="dcterms:modified">2020</meta></span></metadata></package>'
    )
    root = parse_xml(opf.encode(), name="content.opf").getroot()
    meta = root.find(".//{http://www.idpf.org/2007/opf}meta")
    assert meta is not None and meta.text == "2020"


def test_unrepairable_text_loss_is_an_error() -> None:
    # A broken attribute swallows the rest of the document: refuse instead of dropping text.
    body = '<p class="a>First.</p>' + "<p>More text that would vanish.</p>" * 5
    with pytest.raises(EpubError, match="làm mất"):
        parse_xml(_DOC.format(body).encode(), name="worse.xhtml")


def test_zip_limits_are_checked_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every entry used to be read into memory, so a zip bomb could exhaust RAM.
    from yomiflow.content.epub import archive

    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>x</p>")])
    bomb = tmp_path / "bomb.epub"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(bomb, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("OEBPS/zeros.bin", b"\0" * (4 << 20), zipfile.ZIP_DEFLATED)
    with pytest.raises(EpubError, match="tỉ lệ nén"):
        EpubBook.open(bomb)
    monkeypatch.setattr(archive, "MAX_ENTRIES", 3)
    with pytest.raises(EpubError, match="mục trong zip"):
        EpubBook.open(src)
    monkeypatch.setattr(archive, "MAX_ENTRIES", 10_000)
    monkeypatch.setattr(archive, "MAX_UNCOMPRESSED", 100)
    with pytest.raises(EpubError, match="khi giải nén"):
        EpubBook.open(src)


def _lie_about_size(path: Path, name: str, declared: int) -> None:
    """Patch both zip headers of ``name`` to declare ``declared`` uncompressed bytes."""
    data = bytearray(path.read_bytes())
    raw = name.encode()
    for sig, size_at, name_at in ((b"PK\x03\x04", 22, 30), (b"PK\x01\x02", 24, 46)):
        pos = 0
        while (pos := data.find(sig, pos)) != -1:
            if data[pos + name_at : pos + name_at + len(raw)] == raw:
                data[pos + size_at : pos + size_at + 4] = declared.to_bytes(4, "little")
            pos += 4
    path.write_bytes(bytes(data))


def test_entry_larger_than_declared_is_refused_without_inflating_it(tmp_path: Path) -> None:
    # A lying central directory made zf.read inflate up to 2 GiB before truncating.
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>x</p>")])
    bomb = tmp_path / "liar.epub"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(bomb, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("OEBPS/zeros.bin", b"\0" * (8 << 20), zipfile.ZIP_DEFLATED)
    _lie_about_size(bomb, "OEBPS/zeros.bin", 10)
    with pytest.raises(EpubError, match="CRC"):  # stopped at the declared 10 bytes
        EpubBook.open(bomb)


def test_compression_methods_outside_ocf_are_refused(tmp_path: Path) -> None:
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>x</p>")])
    odd = tmp_path / "bz.epub"
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(odd, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, zin.read(info))
        zout.writestr("OEBPS/x.bin", b"abc", zipfile.ZIP_BZIP2)
    with pytest.raises(EpubError, match="kiểu nén zip"):
        EpubBook.open(odd)


def test_validate_epub_checks_structure_and_leaked_placeholders(tmp_path: Path) -> None:
    from yomiflow.content.epub.validate import validate_epub

    good = _book(tmp_path)
    assert validate_epub(good) == []

    leaked = build_epub(
        tmp_path / "leaked.epub",
        [Chapter("ch01.xhtml", "One", "<p>Xin chào &lt;t1&gt;bạn&lt;/t1&gt;.</p>")],
    )
    warnings = validate_epub(leaked)
    assert any("leaked placeholder" in w for w in warnings), warnings

    bad_mime = tmp_path / "bad_mime.epub"
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(bad_mime, "w") as zout:
        for info in zin.infolist():
            method = zipfile.ZIP_DEFLATED if info.filename == "mimetype" else info.compress_type
            zout.writestr(info.filename, zin.read(info), compress_type=method)
    mime_warnings = validate_epub(bad_mime)
    assert any("uncompressed" in w for w in mime_warnings), mime_warnings

    broken_xml = tmp_path / "broken_xml.epub"
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(broken_xml, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename.endswith("ch01.xhtml"):
                data = data.replace(b"</p>", b"</span></p>", 1)
            zout.writestr(info, data, compress_type=info.compress_type)
    xml_warnings = validate_epub(broken_xml)
    assert any("broken XML" in w for w in xml_warnings), xml_warnings
