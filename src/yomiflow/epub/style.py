"""EPUB export styling and embedded Vietnamese fonts (ADR-0022).

Everything stays an in-place edit of the original DOM (ADR-0001): user choices compile into a
single ``yomiflow-style.css`` stylesheet linked last in ``<head>`` of every spine document, plus
optional embedded font files under ``Fonts/``. Built-in fonts are full 4-face OFL TTF families
(Regular, Italic, Bold, BoldItalic) because EPUB 3.0 Core Media Type TTFs work across Kobo,
Kindle, KOReader, Apple Books, Moon+ Reader, and Foliate, and readers cannot reliably synthesize
bold/italic from a single file.
"""

from __future__ import annotations

import io
import json
import logging
import posixpath
import re
import shutil
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fontTools.subset import Options as SubsetOptions
from fontTools.subset import Subsetter
from fontTools.ttLib import TTFont, TTLibError
from lxml import etree
from pydantic import BaseModel, Field, field_validator

from yomiflow.epub.book import XHTML, EpubBook, EpubError, text_of
from yomiflow.epub.fonts import VI_CHARS, missing_vietnamese
from yomiflow.errors import coded
from yomiflow.store.errors import NotFoundError

logger = logging.getLogger(__name__)

BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "bundled_fonts"
CSS_PATH = "yomiflow-style.css"  # next to the OPF
CSS_ID = "yomiflow-style-css"
APPLE_OPTIONS_PATH = "META-INF/com.apple.ibooks.display-options.xml"
MAX_FONT_BYTES = 20 << 20  # 20 MB per font file

FONT_MEDIA_TYPES: dict[str, str] = {
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
ALLOWED_FONT_SUFFIXES = frozenset(FONT_MEDIA_TYPES)

# Characters always kept when subsetting: ASCII printable, all Vietnamese precomposed letters,
# and common book/Vietnamese typography symbols.
_BASE_SUBSET_CHARS = (
    "".join(chr(c) for c in range(0x20, 0x7F))
    + "".join(sorted(VI_CHARS))
    + "\u00a0\u00ab\u00bb\u00b7\u00d7\u00f7\u00b0\u00b1"
    + "\u2013\u2014\u2018\u2019\u201a\u201c\u201d\u201e\u2022\u2026\u2039\u203a\u20ab"
    + "\u2190\u2191\u2192\u2193\u25c6\u25c7\u2605\u2606\u266a\u2661\u203b"
)

TextAlign = Literal["default", "justify", "left"]
FontStyleName = Literal["normal", "italic"]
FontSource = Literal["builtin", "custom"]
FontCategory = Literal["serif", "sans", "custom"]

_CUSTOM_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class ExportStyle(BaseModel):
    """Reader-safe typography and font choices applied at EPUB export (ADR-0022).

    Neutral defaults leave the original book untouched so exports remain byte-compatible unless
    the reader explicitly picks a preset or adjusts an option.
    """

    font_preset: str = "book"  # "book" | "liberation-serif" | "open-sans" | "custom:<id>"
    font_apply_headings: bool = False
    subset_fonts: bool = True
    font_size_pct: int | None = Field(default=None, ge=80, le=150)
    line_height: float | None = Field(default=None, ge=1.1, le=2.4)
    text_align: TextAlign = "default"
    text_indent_em: float | None = Field(default=None, ge=0.0, le=3.5)
    paragraph_gap_em: float | None = Field(default=None, ge=0.0, le=2.0)
    page_margin_pct: float | None = Field(default=None, ge=0.0, le=12.0)
    disable_hyphens: bool = False

    @field_validator("font_preset")
    @classmethod
    def _clean_preset(cls, value: str) -> str:
        clean = value.strip() or "book"
        if clean.startswith("custom:"):
            cid = clean.removeprefix("custom:")
            if not _CUSTOM_ID_RE.fullmatch(cid):
                raise ValueError(f"mã phông chữ không hợp lệ: {cid!r}")
        return clean

    def is_neutral(self) -> bool:
        """True when exporting with this style writes no stylesheet and embeds no font."""
        return (
            self.font_preset == "book"
            and self.font_size_pct is None
            and self.line_height is None
            and self.text_align == "default"
            and self.text_indent_em is None
            and self.paragraph_gap_em is None
            and self.page_margin_pct is None
            and not self.disable_hyphens
        )


STYLE_PRESETS: dict[str, ExportStyle] = {
    "book": ExportStyle(),
    "novel": ExportStyle(
        font_preset="liberation-serif",
        font_apply_headings=False,
        subset_fonts=True,
        line_height=1.5,
        text_align="justify",
        text_indent_em=1.3,
        paragraph_gap_em=0.15,
        disable_hyphens=True,
    ),
    "modern": ExportStyle(
        font_preset="open-sans",
        font_apply_headings=True,
        subset_fonts=True,
        line_height=1.55,
        text_align="left",
        text_indent_em=0.0,
        paragraph_gap_em=0.55,
        disable_hyphens=True,
    ),
}


class FontFaceInfo(BaseModel):
    filename: str
    media_type: str
    weight: int = Field(default=400, ge=100, le=900)
    style: FontStyleName = "normal"
    missing_vi: list[str] = Field(default_factory=list)


class FontFamilyInfo(BaseModel):
    id: str  # "liberation-serif", "open-sans", or "custom:<slug>"
    name: str
    source: FontSource
    category: FontCategory
    faces: list[FontFaceInfo]
    vietnamese_ok: bool
    missing_vi: list[str] = Field(default_factory=list)
    woff2_warning: bool = False


class StyleReport(BaseModel):
    font_family: str | None = None
    embedded_fonts: list[str] = Field(default_factory=list)
    subsetted: bool = False
    bytes_before: int = 0
    bytes_after: int = 0
    css_applied: bool = False
    apple_options: bool = False
    warnings: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------- built-in fonts
_BUILTIN_DEFS: tuple[
    tuple[str, str, FontCategory, tuple[tuple[str, int, FontStyleName], ...]], ...
] = (
    (
        "liberation-serif",
        "Liberation Serif",
        "serif",
        (
            ("LiberationSerif-Regular.ttf", 400, "normal"),
            ("LiberationSerif-Italic.ttf", 400, "italic"),
            ("LiberationSerif-Bold.ttf", 700, "normal"),
            ("LiberationSerif-BoldItalic.ttf", 700, "italic"),
        ),
    ),
    (
        "open-sans",
        "Open Sans",
        "sans",
        (
            ("OpenSans-Regular.ttf", 400, "normal"),
            ("OpenSans-Italic.ttf", 400, "italic"),
            ("OpenSans-Bold.ttf", 700, "normal"),
            ("OpenSans-BoldItalic.ttf", 700, "italic"),
        ),
    ),
)


def _builtin_families() -> list[FontFamilyInfo]:
    out: list[FontFamilyInfo] = []
    for fid, name, category, faces in _BUILTIN_DEFS:
        infos: list[FontFaceInfo] = []
        missing_all: set[str] = set()
        for filename, weight, style in faces:
            path = BUNDLED_FONTS_DIR / filename
            if not path.is_file():
                continue
            miss = sorted(missing_vietnamese(path.read_bytes()))
            missing_all.update(miss)
            infos.append(
                FontFaceInfo(
                    filename=filename,
                    media_type="font/ttf",
                    weight=weight,
                    style=style,
                    missing_vi=miss,
                )
            )
        if infos:
            out.append(
                FontFamilyInfo(
                    id=fid,
                    name=name,
                    source="builtin",
                    category=category,
                    faces=infos,
                    vietnamese_ok=not missing_all,
                    missing_vi=sorted(missing_all),
                    woff2_warning=False,
                )
            )
    return out


# ---------------------------------------------------------------- font inspection & store
def _slug(name: str) -> str:
    clean = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return (clean or "custom-font")[:48]


def _name_record(font: TTFont, name_id: int) -> str:
    table = font.get("name")
    if table is None:
        return ""
    for plat, enc, lang in ((3, 1, 0x0409), (1, 0, 0)):
        rec = table.getName(name_id, plat, enc, lang)
        if rec is not None:
            try:
                value = str(rec.toUnicode()).strip()
            except UnicodeDecodeError:
                continue
            if value:
                return value
    rec = table.getFirstDebugName((name_id,))
    return str(rec).strip() if rec else ""


def _inspect_font(data: bytes, filename: str) -> tuple[str, int, FontStyleName, str, list[str]]:
    """Return ``(family_name, weight, style, suffix, missing_vi)`` or raise coded EpubError."""
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_FONT_SUFFIXES:
        raise coded(
            ValueError(
                f"định dạng phông chữ {suffix or filename!r} không được hỗ trợ "
                "(chỉ nhận .ttf, .otf, .woff, .woff2)"
            ),
            "unsupported_font_format",
            ext=suffix or filename,
        )
    if len(data) > MAX_FONT_BYTES:
        raise coded(
            ValueError(f"tệp phông chữ quá lớn (giới hạn {MAX_FONT_BYTES >> 20} MB)"),
            "font_too_large",
            mb=MAX_FONT_BYTES >> 20,
        )
    try:
        with TTFont(io.BytesIO(data), lazy=True) as font:
            # Prefer Typographic Family (16) over Family (1) when present.
            family = _name_record(font, 16) or _name_record(font, 1) or Path(filename).stem
            subfamily = (_name_record(font, 17) or _name_record(font, 2)).lower()
            os2 = font.get("OS/2")
            weight = int(getattr(os2, "usWeightClass", 400) or 400)
            weight = max(100, min(900, round(weight / 100) * 100))
            fs_sel = int(getattr(os2, "fsSelection", 0) or 0)
            italic = (
                bool(fs_sel & 0x0001)
                or bool(fs_sel & 0x0200)
                or "italic" in subfamily
                or ("oblique" in subfamily)
            )
            cmap = font.getBestCmap() or {}
            if not cmap:
                raise ValueError("bảng ký tự cmap trống")
            missing = sorted(c for c in VI_CHARS if ord(c) not in cmap)
    except (TTLibError, OSError, ValueError, AssertionError) as exc:
        raise coded(
            EpubError(f"không đọc được tệp phông chữ {filename!r}: {exc}"),
            "invalid_font",
            name=filename,
            reason=str(exc),
        ) from exc
    return family, weight, ("italic" if italic else "normal"), suffix, missing


def _custom_meta_path(fonts_dir: Path, slug: str) -> Path:
    return fonts_dir / slug / "meta.json"


def _load_custom_family(folder: Path) -> FontFamilyInfo | None:
    meta_file = folder / "meta.json"
    if not meta_file.is_file():
        return None
    try:
        raw = json.loads(meta_file.read_text(encoding="utf-8"))
        info = FontFamilyInfo.model_validate(raw)
    except OSError, ValueError:
        return None
    # Drop any face whose file disappeared from disk.
    faces = [f for f in info.faces if (folder / f.filename).is_file()]
    if not faces:
        return None
    missing_all = sorted({c for f in faces for c in f.missing_vi})
    return info.model_copy(
        update={
            "faces": faces,
            "vietnamese_ok": not missing_all,
            "missing_vi": missing_all,
            "woff2_warning": any(f.media_type == "font/woff2" for f in faces),
        }
    )


def list_fonts(fonts_dir: Path | None = None) -> list[FontFamilyInfo]:
    """Return built-in OFL families followed by user-uploaded families in ``fonts_dir``."""
    families = _builtin_families()
    if fonts_dir is not None and fonts_dir.is_dir():
        customs: list[FontFamilyInfo] = []
        for child in sorted(fonts_dir.iterdir()):
            if child.is_dir() and (info := _load_custom_family(child)) is not None:
                customs.append(info)
        families.extend(sorted(customs, key=lambda f: f.name.lower()))
    return families


def save_custom_font(
    fonts_dir: Path, data: bytes, filename: str, *, family_id: str | None = None
) -> FontFamilyInfo:
    """Validate and store a user font file under ``fonts_dir/<slug>/``; returns its family info.

    Uploading Regular, Italic, Bold files that share a family name attaches all faces under one
    selectable family entry.
    """
    family_name, weight, style, suffix, missing = _inspect_font(data, filename)
    slug = _slug(family_id.removeprefix("custom:")) if family_id else _slug(family_name)
    if not _CUSTOM_ID_RE.fullmatch(slug):
        slug = _slug(filename)
    folder = fonts_dir / slug
    folder.mkdir(parents=True, exist_ok=True)
    safe_face = f"{slug}-{weight}-{style}{suffix}"
    target = folder / safe_face
    fd, tmp_name = tempfile.mkstemp(dir=folder, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with open(fd, "wb") as fh:
            fh.write(data)
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise

    existing = _load_custom_family(folder)
    faces = [
        f
        for f in (existing.faces if existing else [])
        if not (f.weight == weight and f.style == style)
    ]
    new_face = FontFaceInfo(
        filename=safe_face,
        media_type=FONT_MEDIA_TYPES[suffix],
        weight=weight,
        style=style,
        missing_vi=missing,
    )
    faces.append(new_face)
    faces.sort(key=lambda f: (f.weight, 0 if f.style == "normal" else 1))
    missing_all = sorted({c for f in faces for c in f.missing_vi})
    info = FontFamilyInfo(
        id=f"custom:{slug}",
        name=existing.name if existing else family_name,
        source="custom",
        category="custom",
        faces=faces,
        vietnamese_ok=not missing_all,
        missing_vi=missing_all,
        woff2_warning=any(f.media_type == "font/woff2" for f in faces),
    )
    _custom_meta_path(fonts_dir, slug).write_text(info.model_dump_json(indent=2), encoding="utf-8")
    return info


def delete_custom_font(fonts_dir: Path, font_id: str) -> None:
    """Remove a user-uploaded font family from disk."""
    slug = font_id.removeprefix("custom:").strip()
    if not _CUSTOM_ID_RE.fullmatch(slug):
        raise coded(NotFoundError(f"không tìm thấy phông chữ {font_id!r}"), "font_not_found")
    folder = (fonts_dir / slug).resolve()
    try:
        folder.relative_to(fonts_dir.resolve())
    except ValueError:
        raise coded(
            NotFoundError(f"không tìm thấy phông chữ {font_id!r}"), "font_not_found"
        ) from None
    if not folder.is_dir():
        raise coded(NotFoundError(f"không tìm thấy phông chữ {font_id!r}"), "font_not_found")
    shutil.rmtree(folder)


def _resolve_family(font_preset: str, fonts_dir: Path | None) -> tuple[FontFamilyInfo, Path] | None:
    """Return ``(info, folder)`` for ``font_preset``, or None for ``"book"`` / missing font."""
    if font_preset == "book":
        return None
    if font_preset.startswith("custom:"):
        if fonts_dir is None:
            return None
        slug = font_preset.removeprefix("custom:")
        if not _CUSTOM_ID_RE.fullmatch(slug):
            return None
        folder = fonts_dir / slug
        info = _load_custom_family(folder)
        return (info, folder) if info is not None else None
    for fam in _builtin_families():
        if fam.id == font_preset:
            return fam, BUNDLED_FONTS_DIR
    return None


# ---------------------------------------------------------------- subsetting & embedding
def _book_chars(book: EpubBook) -> str:
    chars: set[str] = set(_BASE_SUBSET_CHARS)
    for item in book.spine_documents():
        if not book.has(item.path):
            continue
        chars.update(text_of(book.document(item.path).getroot()))
    for item in book.manifest.values():
        if "nav" in item.properties and book.has(item.path):
            chars.update(text_of(book.document(item.path).getroot()))
    return "".join(chars)


def _subset_font(data: bytes, suffix: str, chars: str) -> bytes:
    """Subset a font to ``chars`` while retaining kerning/GSUB/GPOS; keeps original flavor."""
    options = SubsetOptions()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.hinting = True
    options.notdef_glyph = True
    options.recalc_timestamp = False
    options.flavor = "woff" if suffix == ".woff" else "woff2" if suffix == ".woff2" else None
    with TTFont(io.BytesIO(data)) as font:
        subsetter = Subsetter(options=options)
        subsetter.populate(text=chars)
        subsetter.subset(font)
        buf = io.BytesIO()
        font.save(buf)
        return buf.getvalue()


def _escape_css_family(name: str) -> str:
    clean = " ".join(name.replace("\r", " ").replace("\n", " ").split())
    return clean.replace("\\", "\\\\").replace('"', '\\"')


def _css_block(
    style: ExportStyle,
    family: FontFamilyInfo | None,
    face_rules: list[str],
) -> str:
    lines: list[str] = ["/* YomiFlow EPUB export styling (ADR-0022) */"]
    lines.extend(face_rules)

    if family is not None:
        fallback = "sans-serif" if family.category == "sans" else "serif"
        fam_q = f'"{_escape_css_family(family.name)}", {fallback}'
        selectors = ["body", "body p", "body li", "body dd", "body dt", "body blockquote"]
        if style.font_apply_headings:
            selectors += [f"body h{n}" for n in range(1, 7)]
        lines.append(f"{', '.join(selectors)} {{ font-family: {fam_q}; }}")
        lines.append(
            "body code, body pre, body kbd, body samp, body tt { font-family: monospace; }"
        )

    body_decls: list[str] = []
    if style.font_size_pct is not None:
        body_decls.append(f"font-size: {style.font_size_pct}%;")
    if style.line_height is not None:
        body_decls.append(f"line-height: {style.line_height:g};")
    if style.page_margin_pct is not None:
        body_decls.append(f"margin-left: {style.page_margin_pct:g}%;")
        body_decls.append(f"margin-right: {style.page_margin_pct:g}%;")
    if style.disable_hyphens:
        body_decls += [
            "-webkit-hyphens: none;",
            "-moz-hyphens: none;",
            "-epub-hyphens: none;",
            "hyphens: none;",
        ]
    if body_decls:
        lines.append("body { " + " ".join(body_decls) + " }")

    if style.line_height is not None:
        # BlitzTricks/Kobo pattern: inherit line-height from body so reader sliders keep working.
        lines.append("body p, body li, body dd, body dt, body blockquote { line-height: inherit; }")

    p_decls: list[str] = []
    if style.text_align in ("justify", "left"):
        p_decls.append(f"text-align: {style.text_align};")
    if style.text_indent_em is not None:
        p_decls.append(f"text-indent: {style.text_indent_em:g}em;")
    if style.paragraph_gap_em is not None:
        p_decls.append("margin-top: 0;")
        p_decls.append(f"margin-bottom: {style.paragraph_gap_em:g}em;")
    if p_decls:
        lines.append("body p { " + " ".join(p_decls) + " }")
    if style.text_align in ("justify", "left"):
        lines.append(f"body blockquote {{ text-align: {style.text_align}; }}")

    return "\n".join(lines) + "\n"


def _set_apple_specified_fonts(book: EpubBook) -> None:
    """Write ``META-INF/com.apple.ibooks.display-options.xml`` with specified-fonts=true."""
    if book.has(APPLE_OPTIONS_PATH):
        try:
            root = etree.fromstring(
                book.read_bytes(APPLE_OPTIONS_PATH),
                etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False),
            )
        except etree.XMLSyntaxError:
            root = etree.Element("display_options")
    else:
        root = etree.Element("display_options")
    platform = root.find("platform[@name='*']")
    if platform is None:
        platform = etree.SubElement(root, "platform", {"name": "*"})
    opt = platform.find("option[@name='specified-fonts']")
    if opt is None:
        opt = etree.SubElement(platform, "option", {"name": "specified-fonts"})
    opt.text = "true"
    payload = etree.tostring(root, encoding="utf-8", xml_declaration=True, pretty_print=True)
    book.put_container_file(APPLE_OPTIONS_PATH, payload)


def _link_style_sheet(book: EpubBook, css_text: str) -> None:
    base_dir = posixpath.dirname(book.opf_path)
    css_path = posixpath.normpath(posixpath.join(base_dir, CSS_PATH))
    encoded = css_text.encode("utf-8")
    if book.has(css_path):
        book.write_bytes(css_path, encoded)
    else:
        book.add_item(css_path, "text/css", encoded, item_id=CSS_ID)
    for item in book.spine_documents():
        if not book.has(item.path):
            continue
        root = book.document(item.path).getroot()
        head = root.find(f"{XHTML}head")
        if head is None:
            head = etree.Element(f"{XHTML}head")
            root.insert(0, head)
        href = quote(posixpath.relpath(css_path, posixpath.dirname(item.path) or "."))
        existing = [
            link
            for link in head.iter(f"{XHTML}link")
            if link.get("href") == href and "stylesheet" in (link.get("rel") or "").lower().split()
        ]
        for link in existing:
            parent = link.getparent()
            if parent is not None:
                parent.remove(link)
        # Always last in <head> so our rules beat the book's defaults without !important.
        etree.SubElement(
            head, f"{XHTML}link", {"rel": "stylesheet", "type": "text/css", "href": href}
        )


def apply_export_style(
    book: EpubBook,
    style: ExportStyle | None,
    *,
    fonts_dir: Path | None = None,
) -> StyleReport:
    """Embed the selected font (optionally subsetted) and append ``yomiflow-style.css``."""
    report = StyleReport()
    if style is None or style.is_neutral():
        return report

    face_rules: list[str] = []
    family: FontFamilyInfo | None = None
    if style.font_preset != "book":
        resolved = _resolve_family(style.font_preset, fonts_dir)
        if resolved is None:
            report.warnings.append(f"không tìm thấy phông chữ {style.font_preset!r}; giữ phông gốc")
        else:
            family, folder = resolved
            report.font_family = family.name
            if not family.vietnamese_ok:
                sample = "".join(family.missing_vi[:8])
                report.warnings.append(
                    f"phông {family.name!r} thiếu {len(family.missing_vi)} ký tự tiếng Việt "
                    f"(ví dụ: {sample})"
                )
            if family.woff2_warning:
                report.warnings.append(
                    f"phông {family.name!r} dùng định dạng WOFF2; máy đọc Kobo/Kindle đời cũ "
                    "có thể không hiển thị được"
                )
            chars = _book_chars(book) if style.subset_fonts else ""
            base_dir = posixpath.dirname(book.opf_path)
            slug = _slug(family.id.removeprefix("custom:"))
            for face in family.faces:
                src_path = folder / face.filename
                if not src_path.is_file():
                    continue
                raw = src_path.read_bytes()
                suffix = src_path.suffix.lower()
                out_data = raw
                report.bytes_before += len(raw)
                if style.subset_fonts:
                    try:
                        out_data = _subset_font(raw, suffix, chars)
                        report.subsetted = True
                    except Exception as exc:  # unusual font table: keep full file safely
                        logger.warning("không subset được phông %s: %s", face.filename, exc)
                        report.warnings.append(
                            f"không rút gọn được {face.filename}; giữ nguyên tệp gốc"
                        )
                        out_data = raw
                report.bytes_after += len(out_data)
                dest_name = f"yf-{slug}-{face.weight}-{face.style}{suffix}"
                dest_path = posixpath.normpath(posixpath.join(base_dir, "Fonts", dest_name))
                item_id = f"yf-font-{slug}-{face.weight}-{face.style}"
                if book.has(dest_path):
                    book.write_bytes(dest_path, out_data)
                else:
                    book.add_item(dest_path, face.media_type, out_data, item_id=item_id)
                report.embedded_fonts.append(dest_path)
                rel_url = quote(posixpath.relpath(dest_path, base_dir or "."))
                face_rules.append(
                    "@font-face {\n"
                    f'  font-family: "{_escape_css_family(family.name)}";\n'
                    f"  font-style: {face.style};\n"
                    f"  font-weight: {face.weight};\n"
                    f'  src: url("{rel_url}");\n'
                    "}"
                )
            if report.embedded_fonts:
                _set_apple_specified_fonts(book)
                report.apple_options = True

    css = _css_block(style, family, face_rules)
    _link_style_sheet(book, css)
    report.css_applied = True
    return report
