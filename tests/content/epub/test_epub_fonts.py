import hashlib
import re
import zipfile
from pathlib import Path

import pytest
from support.epub_builder import VI_CHARS, Chapter, Resource, build_epub, build_font

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.fonts import fix_fonts, missing_vietnamese

CSS = """@font-face { font-family: "FixtureSerif"; src: url(../Fonts/body.ttf); }
@font-face { font-family: 'Deco'; src: url("../Fonts/deco.ttf") format("truetype"); }
body { font-family: "FixtureSerif", serif; margin: 0 }
.title { font-family: Deco, sans-serif; font-weight: bold }
"""
BODY = '<h1 class="title">Title</h1><p>One.</p><p>Two.</p><p>Three.</p><p class="title">Deco</p>'


def _book(tmp_path: Path, body_chars: str) -> Path:
    return build_epub(
        tmp_path / "f.epub",
        [Chapter("ch01.xhtml", "One", BODY)],
        css=CSS,
        resources=[
            Resource("Fonts/body.ttf", "font/ttf", build_font(body_chars), "font-body"),
            Resource("Fonts/deco.ttf", "font/ttf", build_font("abcdefT", family="Deco"), "deco"),
        ],
    )


def test_cmap_check() -> None:
    assert missing_vietnamese(build_font(VI_CHARS)) == set()
    assert missing_vietnamese(build_font(VI_CHARS.replace("ệ", ""))) == {"ệ"}


def test_body_font_missing_glyph_is_removed(tmp_path: Path) -> None:
    book = EpubBook.open(_book(tmp_path, VI_CHARS.replace("ệ", "")))
    report = fix_fonts(book)
    assert report.removed_families == ["FixtureSerif"]
    assert report.removed_files == ["OEBPS/Fonts/body.ttf"]
    assert "Deco" in report.special_missing
    out = EpubBook.open(book.save(tmp_path / "out.epub"))
    css = out.read_bytes("OEBPS/Styles/style.css").decode()
    assert "FixtureSerif" not in css
    assert "font-family: serif" in css
    assert "Deco" in css  # special font is only reported
    assert "font-body" not in out.manifest
    assert not out.has("OEBPS/Fonts/body.ttf")
    assert out.has("OEBPS/Fonts/deco.ttf")


def test_a_picture_named_as_the_font_is_kept(tmp_path: Path) -> None:
    css = "@font-face { font-family: Odd; src: url(../Images/map.png) } p { font-family: Odd }"
    picture = Resource("Images/map.png", "image/png", b"\x89PNG", "map")
    body = '<p>One.</p><p><img src="../Images/map.png" alt=""/></p>'
    book = EpubBook.open(
        build_epub(
            tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)], css=css, resources=[picture]
        )
    )
    report = fix_fonts(book)
    assert (report.removed_families, report.removed_files) == (["Odd"], [])
    assert EpubBook.open(book.save(tmp_path / "o.epub")).has("OEBPS/Images/map.png")


@pytest.mark.parametrize(
    "bad",
    [
        "p { color: red; *zoom: 1; margin: 1px }",
        "p { color: red; color red; margin: 1px }",
        "} p { color: red; margin: 1px }",
        "p { color: red; margin: 1px; // note\n top: 0 }",
        "p { color: red; margin: 1px } trailing garbage",
        "@media print { p { *zoom: 1 } } p { color: red; margin: 1px }",
    ],
)
def test_invalid_css_does_not_stop_a_font_from_being_removed(tmp_path: Path, bad: str) -> None:
    """Real books carry IE hacks and typos; reading apps skip them, and so must the export."""
    src = _book(tmp_path, VI_CHARS.replace("ệ", ""))
    book = EpubBook.open(src)
    path = "OEBPS/Styles/style.css"
    book.write_bytes(path, f"{CSS}\n.a {{ top: 1px }}\n{bad}".encode())
    # The same mistake in an inline style, which goes through the same rewriting.
    doc = book.document("OEBPS/Text/ch01.xhtml")
    para = next(el for el in doc.iter() if str(el.tag).endswith("}p"))
    para.set("style", "*zoom: 1; font-family: FixtureSerif, serif; color: blue")
    assert fix_fonts(book).removed_families == ["FixtureSerif"]
    css = " ".join(book.read_bytes(path).decode().split())
    assert "FixtureSerif" not in css
    assert "Deco" in css
    style = para.get("style") or ""
    assert "zoom" not in style and "font-family: serif;" in style and "color: blue" in style
    # The valid rules and declarations around the mistake survive.
    for kept in ("top: 1px", "color: red", "margin: 1px"):
        assert kept in css


def test_complete_font_is_kept_byte_for_byte(tmp_path: Path) -> None:
    src = _book(tmp_path, VI_CHARS + "abc")
    book = EpubBook.open(src)
    report = fix_fonts(book)
    assert report.removed_families == []
    assert "FixtureSerif" in report.ok_families
    out = EpubBook.open(book.save(tmp_path / "out.epub"))
    assert out.read_bytes("OEBPS/Fonts/body.ttf") == EpubBook.open(src).read_bytes(
        "OEBPS/Fonts/body.ttf"
    )
    assert out.read_bytes("OEBPS/Styles/style.css") == CSS.encode()


_IDPF = "http://www.idpf.org/2008/embedding"


def _obfuscate_idpf(data: bytes, uid: str) -> bytes:
    # OCF 3.3 §4.4: key = SHA-1 of the unique identifier minus U+0020/0009/000D/000A only
    key = hashlib.sha1(re.sub(r"[ \t\r\n]", "", uid).encode()).digest()
    head = bytes(b ^ key[i % len(key)] for i, b in enumerate(data[:1040]))
    return head + data[1040:]


def _obfuscate_adobe(data: bytes, uuid_hex: str) -> bytes:
    key = bytes.fromhex(uuid_hex)
    head = bytes(b ^ key[i % len(key)] for i, b in enumerate(data[:1024]))
    return head + data[1024:]


def _with_encryption(src: Path, algorithm: str, uris: list[str], obfuscate: bool) -> Path:
    """Rewrite ``src`` adding META-INF/encryption.xml (and IDPF-obfuscating the listed fonts)."""
    out = src.with_name("enc.epub")
    entries = "".join(
        f'<enc:EncryptedData><enc:EncryptionMethod Algorithm="{algorithm}"/>'
        f'<enc:CipherData><enc:CipherReference URI="{u}"/></enc:CipherData></enc:EncryptedData>'
        for u in uris
    )
    xml = (
        '<?xml version="1.0"?><encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
        f' xmlns:enc="http://www.w3.org/2001/04/xmlenc#">{entries}</encryption>'
    )
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if obfuscate and info.filename in uris:
                data = _obfuscate_idpf(data, "urn:yomiflow:fixture")
            zout.writestr(info, data)
        zout.writestr("META-INF/encryption.xml", xml, zipfile.ZIP_DEFLATED)
    return out


def test_obfuscated_complete_font_is_read_correctly_and_kept(tmp_path: Path) -> None:
    # Obfuscated fonts used to be unreadable, so they counted as missing every glyph.
    src = _with_encryption(_book(tmp_path, VI_CHARS), _IDPF, ["OEBPS/Fonts/body.ttf"], True)
    book = EpubBook.open(src)
    assert missing_vietnamese(book.font_bytes("OEBPS/Fonts/body.ttf")) == set()
    assert fix_fonts(book).removed_families == []


def test_removing_an_obfuscated_font_drops_its_encryption_entry(tmp_path: Path) -> None:
    src = _with_encryption(
        _book(tmp_path, VI_CHARS.replace("ệ", "")), _IDPF, ["OEBPS/Fonts/body.ttf"], True
    )
    book = EpubBook.open(src)
    assert fix_fonts(book).removed_files == ["OEBPS/Fonts/body.ttf"]
    out = book.save(tmp_path / "out.epub")
    with zipfile.ZipFile(out) as zf:
        assert "META-INF/encryption.xml" not in zf.namelist()  # nothing left to describe
    EpubBook.open(out)


def test_drm_encrypted_book_is_refused_with_a_clear_error(tmp_path: Path) -> None:
    aes = "http://www.w3.org/2001/04/xmlenc#aes128-cbc"
    src = _with_encryption(_book(tmp_path, VI_CHARS), aes, ["OEBPS/Text/ch01.xhtml"], False)
    with pytest.raises(EpubError, match="DRM"):
        EpubBook.open(src)


def test_other_obfuscated_fonts_stay_listed(tmp_path: Path) -> None:
    fonts = ["OEBPS/Fonts/body.ttf", "OEBPS/Fonts/deco.ttf"]
    src = _with_encryption(_book(tmp_path, VI_CHARS.replace("ệ", "")), _IDPF, fonts, True)
    book = EpubBook.open(src)
    fix_fonts(book)
    out = EpubBook.open(book.save(tmp_path / "out.epub"))
    assert out.obfuscated == {"OEBPS/Fonts/deco.ttf": _IDPF}
    assert missing_vietnamese(out.font_bytes("OEBPS/Fonts/deco.ttf")) != set(VI_CHARS)


def test_adobe_obfuscation_uses_the_uuid_identifier(tmp_path: Path) -> None:
    # The unique-identifier can be an ISBN; Adobe keys come from the urn:uuid identifier.
    uuid_hex = "0123456789abcdef0123456789abcdef"
    src = _book(tmp_path, VI_CHARS)
    out = tmp_path / "adobe.epub"
    enc = (
        '<?xml version="1.0"?><encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"'
        ' xmlns:enc="http://www.w3.org/2001/04/xmlenc#"><enc:EncryptedData>'
        '<enc:EncryptionMethod Algorithm="http://ns.adobe.com/pdf/enc#RC"/><enc:CipherData>'
        '<enc:CipherReference URI="/OEBPS/Fonts/body.ttf"/></enc:CipherData>'
        "</enc:EncryptedData></encryption>"
    )
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(out, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "OEBPS/Fonts/body.ttf":
                data = _obfuscate_adobe(data, uuid_hex)
            if info.filename == "OEBPS/content.opf":
                data = data.replace(
                    b"<dc:title>",
                    b"<dc:identifier>urn:uuid:01234567-89ab-cdef-0123-456789abcdef</dc:identifier>"
                    b"<dc:title>",
                )
                data = data.replace(b"urn:yomiflow:fixture", b"isbn:9780000000000")
            zout.writestr(info, data)
        zout.writestr("META-INF/encryption.xml", enc, zipfile.ZIP_DEFLATED)
    book = EpubBook.open(out)
    assert missing_vietnamese(book.font_bytes("OEBPS/Fonts/body.ttf")) == set()
    assert fix_fonts(book).removed_families == []


def test_new_identifier_reobfuscates_kept_fonts(tmp_path: Path) -> None:
    src = _with_encryption(_book(tmp_path, VI_CHARS), _IDPF, ["OEBPS/Fonts/body.ttf"], True)
    book = EpubBook.open(src)
    real = book.font_bytes("OEBPS/Fonts/body.ttf")
    book.set_identifier("urn:uuid:11111111-2222-3333-4444-555555555555")
    out = EpubBook.open(book.save(tmp_path / "out.epub"))
    assert out.metadata("identifier") == ["urn:uuid:11111111-2222-3333-4444-555555555555"]
    assert out.read_bytes("OEBPS/Fonts/body.ttf") != real  # still obfuscated…
    assert out.font_bytes("OEBPS/Fonts/body.ttf") == real  # …with the new key
