"""Detect embedded fonts that cannot render Vietnamese and strip them from body text.

Policy (ADR-0001): a body-text font whose cmap misses any Vietnamese letter is removed
(``@font-face`` rule, the family name in ``font-family`` stacks, and the font file) so reading apps
fall back to a system font. Fonts used only by special blocks are reported, not touched.
"""

from __future__ import annotations

import io
import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

import tinycss2
from lxml import etree

from yomiflow.content.epub.book import EpubBook, ManifestItem, resolve_href
from yomiflow.content.epub.markup import XHTML, text_of

logger = logging.getLogger(__name__)

_VI_BASES = "aăâeêioôơuưy"
_VI_TONES = ("", "̀", "́", "̉", "̃", "̣")
VI_CHARS = frozenset(
    unicodedata.normalize("NFC", base + tone)
    for case in (_VI_BASES, _VI_BASES.upper())
    for base in case
    for tone in _VI_TONES
) | frozenset("đĐ")

# A family that styles at least this share of paragraphs counts as body text.
BODY_SHARE = 0.4
_GENERIC = frozenset({"serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui"})


@dataclass(frozen=True, slots=True)
class FontFace:
    family: str
    css_path: str  # stylesheet path, or document path for <style>
    font_paths: tuple[str, ...]


@dataclass
class FontReport:
    removed_families: list[str] = field(default_factory=list)
    removed_files: list[str] = field(default_factory=list)
    special_missing: dict[str, list[str]] = field(default_factory=dict)
    ok_families: list[str] = field(default_factory=list)


def _family_names(value: str) -> list[str]:
    names = []
    for part in value.split(","):
        name = part.strip().strip("'\"").strip()
        if name:
            names.append(name)
    return names


def _font_faces(css: str, css_path: str) -> Iterator[FontFace]:
    for rule in tinycss2.parse_stylesheet(css, skip_whitespace=True, skip_comments=True):
        if rule.type != "at-rule" or rule.lower_at_keyword != "font-face" or rule.content is None:
            continue
        family = ""
        srcs: list[str] = []
        for decl in tinycss2.parse_blocks_contents(
            rule.content, skip_whitespace=True, skip_comments=True
        ):
            if decl.type != "declaration":
                continue
            if decl.lower_name == "font-family":
                names = _family_names(tinycss2.serialize(decl.value))
                family = names[0] if names else ""
            elif decl.lower_name == "src":
                for token in decl.value:
                    if token.type == "url":
                        srcs.append(resolve_href(css_path, token.value))
                    elif token.type == "function" and token.lower_name == "url":
                        args = [t for t in token.arguments if t.type == "string"]
                        if args:
                            srcs.append(resolve_href(css_path, args[0].value))
        if family:
            yield FontFace(family, css_path, tuple(srcs))


def _is_font(item: ManifestItem) -> bool:
    if item.path.lower().endswith((".ttf", ".otf", ".woff", ".woff2")):
        return True
    return re.search(r"font|opentype", item.media_type) is not None


def _stylesheets(book: EpubBook) -> Iterator[tuple[str, str, etree._Element | None]]:
    """(path, css text, <style> element or None) for every stylesheet of the book."""
    for item in book.manifest.values():
        if item.media_type == "text/css" and book.has(item.path):
            yield item.path, book.read_bytes(item.path).decode("utf-8", errors="replace"), None
    for item in book.spine_documents():
        for style in book.document(item.path).iter(f"{XHTML}style"):
            yield item.path, style.text or "", style


def missing_vietnamese(data: bytes) -> set[str]:
    """Vietnamese letters absent from a TTF/OTF/WOFF/WOFF2 font's cmap."""
    from fontTools.ttLib import TTFont  # not at start: it takes long, and few runs need it

    try:
        font = TTFont(io.BytesIO(data), lazy=True)
        cmap = font.getBestCmap() or {}
    except Exception as exc:  # fontTools fails in many ways on a damaged table (zlib, struct…)
        logger.warning("không đọc được phông chữ (%s); coi như nó thiếu mọi ký tự tiếng Việt", exc)
        return set(VI_CHARS)
    return {c for c in VI_CHARS if ord(c) not in cmap}


def _paragraph_families(book: EpubBook) -> Counter[str]:
    """How many text paragraphs use each family first in their effective font stack."""
    # Imported here to keep fonts usable without the CSS machinery in unit tests of cmap logic.
    import cssselect2

    from yomiflow.content.epub.css import StyleResolver, document_stylesheets

    counts: Counter[str] = Counter()
    for item in book.spine_documents():
        tree = book.document(item.path)
        resolver = StyleResolver(document_stylesheets(book, item.path, tree))
        families: dict[etree._Element, str] = {}
        for wrapper in cssselect2.ElementWrapper.from_xml_root(tree).iter_subtree():
            el = wrapper.etree_element
            parent = el.getparent()
            inherited = families.get(parent, "") if parent is not None else ""
            declared = resolver.declared(wrapper)
            value = declared.get("font-family")
            names = _family_names(value) if value else []
            fam = (
                next((n for n in names if n.lower() not in _GENERIC), inherited)
                if names
                else inherited
            )
            families[el] = fam
            if el.tag == f"{XHTML}p" and text_of(el).strip() and fam:
                counts[fam] += 1
        counts["\0total"] += sum(1 for p in tree.iter(f"{XHTML}p") if text_of(p).strip())
    return counts


def _rewrite_css(css: str, drop: set[str]) -> str:
    """Remove @font-face rules and font-family mentions of the ``drop`` families."""
    lowered = {d.lower() for d in drop}
    out: list[str] = []
    for node in tinycss2.parse_stylesheet(css):
        if node.type == "error":
            continue  # invalid CSS: reading apps skip it, and tinycss2 cannot write it back
        if node.type == "at-rule" and node.lower_at_keyword == "font-face":
            faces = list(_font_faces(node.serialize(), ""))
            if faces and faces[0].family.lower() in lowered:
                continue
        if node.type == "qualified-rule":
            body = _rewrite_declarations(tinycss2.serialize(node.content), lowered)
            out.append(f"{tinycss2.serialize(node.prelude)}{{{body}}}")
            continue
        out.append(node.serialize())
    return "".join(out)


def _rewrite_declarations(block: str, lowered: set[str]) -> str:
    parts: list[str] = []
    for decl in tinycss2.parse_blocks_contents(block):
        if decl.type == "error":
            continue  # e.g. the IE hack "*zoom: 1" (see _rewrite_css)
        if decl.type == "declaration" and decl.lower_name == "font-family":
            keep = [
                raw.strip()
                for raw in tinycss2.serialize(decl.value).split(",")
                if raw.strip().strip("'\"").strip().lower() not in lowered
            ]
            if not keep:
                continue
            important = " !important" if decl.important else ""
            parts.append(f"{decl.name}: {', '.join(keep)}{important};")
        elif decl.type == "declaration":
            important = " !important" if decl.important else ""
            parts.append(f"{decl.name}:{tinycss2.serialize(decl.value)}{important};")
        else:
            parts.append(decl.serialize())
    return "".join(parts)


def fix_fonts(book: EpubBook) -> FontReport:
    report = FontReport()
    faces: list[FontFace] = []
    for path, css, _ in _stylesheets(book):
        faces.extend(_font_faces(css, path))
    if not faces:
        return report
    missing_by_family: dict[str, set[str]] = {}
    for face in faces:
        miss = missing_by_family.setdefault(face.family, set())
        for font_path in face.font_paths:
            if book.has(font_path):
                miss |= missing_vietnamese(book.font_bytes(font_path))
    counts = _paragraph_families(book)
    total = max(counts.pop("\0total", 0), 1)
    drop: set[str] = set()
    for family, missing in sorted(missing_by_family.items()):
        if not missing:
            report.ok_families.append(family)
        elif counts.get(family, 0) / total >= BODY_SHARE:
            drop.add(family)
        else:
            report.special_missing[family] = sorted(missing)[:10]
    if not drop:
        return report
    report.removed_families = sorted(drop)
    for path, css, style_el in list(_stylesheets(book)):
        new = _rewrite_css(css, drop)
        if new == css:
            continue
        if style_el is None:
            book.write_bytes(path, new.encode("utf-8"))
        else:
            style_el.text = new
    for item in book.spine_documents():
        for el in book.document(item.path).iter():
            style = el.get("style") if isinstance(el.tag, str) else None
            if style and "font-family" in style:
                el.set("style", _rewrite_declarations(style, {d.lower() for d in drop}))
    still_used = {p for f in faces if f.family not in drop for p in f.font_paths}
    for face in faces:
        if face.family not in drop:
            continue
        for font_path in face.font_paths:
            font_item = book.item_by_path(font_path)
            # A careless style sheet may name a picture or itself as the font: pages need those.
            if font_item is None or not _is_font(font_item):
                continue
            if font_path not in still_used:
                book.remove_item(font_item.id)
                report.removed_files.append(font_path)
    logger.info("fonts removed for missing Vietnamese glyphs: %s", report.removed_families)
    return report
