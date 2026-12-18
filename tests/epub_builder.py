"""Synthetic EPUB 3 builder for tests: every byte is generated here, no copyrighted text."""

from __future__ import annotations

import io
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

XHTML_NS = "http://www.w3.org/1999/xhtml"
EPUB_NS = "http://www.idpf.org/2007/ops"

CONTAINER_XML = """<?xml version="1.0" encoding="UTF-8"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

_VI_BASES = "aăâeêioôơuưy"
_VI_TONES = ("", "̀", "́", "̉", "̃", "̣")
VI_CHARS = (
    "".join(
        unicodedata.normalize("NFC", base + tone)
        for case in (_VI_BASES, _VI_BASES.upper())
        for base in case
        for tone in _VI_TONES
    )
    + "đĐ"
)


@dataclass
class Chapter:
    file_name: str
    title: str
    body: str
    css_hrefs: list[str] = field(default_factory=lambda: ["../Styles/style.css"])
    lang: str = "en"
    head_extra: str = ""
    in_toc: bool = True  # False: a continuation file publishers split off a chapter


@dataclass
class Resource:
    href: str
    media_type: str
    data: bytes
    item_id: str


def chapter_xhtml(ch: Chapter) -> str:
    links = "\n".join(
        f'  <link rel="stylesheet" type="text/css" href="{href}"/>' for href in ch.css_hrefs
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<!DOCTYPE html>\n"
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" lang="{ch.lang}" xml:lang="{ch.lang}">\n'
        f"<head>\n  <title>{ch.title}</title>\n{links}\n{ch.head_extra}</head>\n"
        f"<body>\n{ch.body}\n</body>\n</html>\n"
    )


def _nav_xhtml(chapters: list[Chapter]) -> str:
    items = "\n".join(
        f'      <li><a href="Text/{ch.file_name}">{ch.title}</a></li>'
        for ch in chapters
        if ch.in_toc
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="{XHTML_NS}" xmlns:epub="{EPUB_NS}" lang="en" xml:lang="en">\n'
        "<head><title>Contents</title></head>\n<body>\n"
        f'  <nav epub:type="toc" id="toc">\n    <ol>\n{items}\n    </ol>\n  </nav>\n'
        "</body>\n</html>\n"
    )


def _opf(
    title: str,
    chapters: list[Chapter],
    resources: list[Resource],
    *,
    language: str = "en",
    page_progression: str | None = None,
    meta_extra: str = "",
) -> str:
    manifest = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
    ]
    manifest += [
        f'    <item id="ch{i:02d}" href="Text/{ch.file_name}" media-type="application/xhtml+xml"/>'
        for i, ch in enumerate(chapters, start=1)
    ]
    manifest += [
        f'    <item id="{r.item_id}" href="{r.href}" media-type="{r.media_type}"/>'
        for r in resources
    ]
    spine = "\n".join(f'    <itemref idref="ch{i:02d}"/>' for i in range(1, len(chapters) + 1))
    items = "\n".join(manifest)
    direction = f' page-progression-direction="{page_progression}"' if page_progression else ""
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '    <dc:identifier id="uid">urn:yomiflow:fixture</dc:identifier>\n'
        f"    <dc:title>{title}</dc:title>\n"
        f"    <dc:language>{language}</dc:language>\n"
        '    <meta property="dcterms:modified">2026-01-01T00:00:00Z</meta>\n'
        f"{meta_extra}"
        "  </metadata>\n"
        f"  <manifest>\n{items}\n  </manifest>\n"
        f"  <spine{direction}>\n{spine}\n  </spine>\n"
        "</package>\n"
    )


DEFAULT_CSS = "p { margin: 0; text-indent: 1em; }\n"


def build_epub(
    out_path: Path,
    chapters: list[Chapter],
    *,
    title: str = "Fixture Book",
    css: str = DEFAULT_CSS,
    resources: list[Resource] | None = None,
    language: str = "en",
    page_progression: str | None = None,
    meta_extra: str = "",
) -> Path:
    """``language`` goes to ``dc:language`` only (each Chapter has its own ``lang``);
    ``page_progression`` to the spine (``rtl`` for a Japanese book)."""
    res = [Resource("Styles/style.css", "text/css", css.encode(), "css"), *(resources or [])]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as zf:
        # OCF: mimetype must be the first entry and stored uncompressed.
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", CONTAINER_XML, zipfile.ZIP_DEFLATED)
        opf = _opf(
            title,
            chapters,
            res,
            language=language,
            page_progression=page_progression,
            meta_extra=meta_extra,
        )
        zf.writestr("OEBPS/content.opf", opf, zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", _nav_xhtml(chapters), zipfile.ZIP_DEFLATED)
        for ch in chapters:
            zf.writestr(f"OEBPS/Text/{ch.file_name}", chapter_xhtml(ch), zipfile.ZIP_DEFLATED)
        for r in res:
            zf.writestr(f"OEBPS/{r.href}", r.data, zipfile.ZIP_DEFLATED)
    return out_path


# Italic carried only by class; s1 is meaningless; italic inside italic must render upright.
CALIBRE_CSS = """.calibre { display: block; font-size: 1em; }
.calibre1 { font-style: italic; }
.calibre2 { font-weight: bold; }
.calibre3 { font-style: normal; }
.s1 { }
"""

CALIBRE_SOUP_BODY = (
    '<p class="calibre"><span class="s1">She said, </span><span class="s1">“</span>'
    '<span class="calibre1">Wait</span><span class="s1">.”</span></p>\n'
    '<p class="calibre"><span class="calibre1">Nested <span class="calibre1">upright</span>'
    " again.</span></p>"
)

# A noteref is a single (void) token; the aside is its own block.
FOOTNOTE_BODY = """<p>A spell<a epub:type="noteref" href="#fn1" id="ref1">1</a> was cast.</p>
<aside epub:type="footnote" id="fn1"><p><a href="#ref1">1</a> An invented note.</p></aside>"""

RUBY_BODY = "<p>The <ruby>Holy Sword<rp>(</rp><rt>Excalibar</rt><rp>)</rp></ruby> shone.</p>"

# Two scenes split by three different break styles, dialogue and a monologue.
SCENE_BREAK_BODY = """<h1>Chapter One</h1>
<p>The morning was quiet in the little town.</p>
<p>“Good morning,” said Rin. “Did you sleep well?”</p>
<p>“Not at all,” Tomo answered.</p>
<hr class="section-break"/>
<p>The guild hall smelled of bread.</p>
<p><i>I should not have come here,</i> Tomo thought.</p>
<p>* * *</p>
<p>Night fell over the river.</p>
<p>◇◆◇</p>
<p>“We leave at dawn,” Rin said.</p>"""


def build_font(chars: str, *, family: str = "FixtureSerif") -> bytes:
    """Tiny TrueType font whose cmap covers exactly ``chars`` (box glyphs)."""
    from fontTools.fontBuilder import FontBuilder
    from fontTools.pens.ttGlyphPen import TTGlyphPen

    names = {ord(c): f"uni{ord(c):04X}" for c in dict.fromkeys(chars)}
    glyph_order = [".notdef", *names.values()]
    glyphs: dict[str, Any] = {}
    for name in glyph_order:
        pen = TTGlyphPen(None)
        pen.moveTo((0, 0))
        pen.lineTo((0, 500))
        pen.lineTo((400, 500))
        pen.closePath()
        glyphs[name] = pen.glyph()
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(names)
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({name: (500, 0) for name in glyph_order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": family, "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


# A Japanese chapter (invented text): 「」 speech, a (…) thought, a whole-block 『…』 voice, a
# 『title』 in narration, furigana ruby, emphasis-dot ruby, <rb> ruby and a ◇ scene break.
JA_BODY = """<h1>第一章　朝</h1>
<p>　小さな町の朝は静かだった。</p>
<p>「おはよう、トモ先輩。よく眠れましたか？」と<ruby>水城<rt>みずき</rt></ruby>リンが言った。</p>
<p>「俺は全然だよ」とトモは答えた。</p>
<p>◇　◇　◇</p>
<p>（どうしてここに来たんだろう……）</p>
<p>『聞こえるか、リン』</p>
<p>ギルドの<ruby>酒場<rt>・・</rt></ruby>はパンの<ruby><rb>匂</rb><rp>（</rp><rt>にお</rt><rp>）</rp></ruby>いがした。棚には『魔法の書』があった。</p>"""

# How Japanese retail EPUBs lay text out: vertical lines, right-to-left pages.
JA_VERTICAL_CSS = """html { -epub-writing-mode: vertical-rl; writing-mode: vertical-rl; }
p { margin: 0; word-break: break-all; text-combine-upright: none; }
"""
