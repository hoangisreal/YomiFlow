"""Computed inline style for XHTML and span-soup cleanup.

Only the properties that carry meaning in translated prose are computed: italic, bold, small caps,
text decoration and super/subscript. A ``<span>`` whose effective style equals its parent's and
which declares nothing else we cannot reason about is unwrapped; anything uncertain is kept so it
becomes a placeholder rather than silently losing formatting.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from functools import lru_cache

import cssselect2
import tinycss2
from lxml import etree

from yomiflow.content.epub.book import EpubBook, resolve_href
from yomiflow.content.epub.markup import XHTML

logger = logging.getLogger(__name__)

INHERITED = ("font-style", "font-weight", "font-variant")
TRACKED = (*INHERITED, "text-decoration", "vertical-align")

# Declarations that do not change how a span renders relative to its parent.
_NEUTRAL_VALUES: dict[str, frozenset[str]] = {
    "font-size": frozenset({"1em", "100%", "inherit", "medium", "1rem"}),
    "display": frozenset({"inline"}),
    "line-height": frozenset({"inherit", "normal"}),
    # Defaults that Google Docs exports restate on every run (fan-translation EPUBs); only these
    # exact values are neutral, so a real highlight or font change still keeps its span.
    "background-color": frozenset({"transparent", "inherit"}),
    "font-family": frozenset({"inherit"}),
    "white-space": frozenset({"normal", "pre-wrap"}),
    "white-space-collapse": frozenset({"preserve", "collapse"}),
    "font-variant-position": frozenset({"normal"}),
    "font-variant-numeric": frozenset({"normal"}),
    "font-variant-east-asian": frozenset({"normal"}),
    "font-variant-alternates": frozenset({"normal"}),
    "font-variant-ligatures": frozenset({"normal"}),
}
_UNWRAPPABLE = frozenset({"span", "font"})
_KEEP_ATTRS_IGNORED = frozenset(
    {"class", "style", "lang", "dir", "{http://www.w3.org/XML/1998/namespace}lang"}
)

_UA: dict[str, dict[str, str]] = {
    "i": {"font-style": "italic"},
    "em": {"font-style": "italic"},
    "cite": {"font-style": "italic"},
    "var": {"font-style": "italic"},
    "dfn": {"font-style": "italic"},
    "b": {"font-weight": "bold"},
    "strong": {"font-weight": "bold"},
    "th": {"font-weight": "bold"},
    **{f"h{n}": {"font-weight": "bold"} for n in range(1, 7)},
    "u": {"text-decoration": "underline"},
    "ins": {"text-decoration": "underline"},
    "s": {"text-decoration": "line-through"},
    "strike": {"text-decoration": "line-through"},
    "del": {"text-decoration": "line-through"},
    "sup": {"vertical-align": "super"},
    "sub": {"vertical-align": "sub"},
}


@dataclass(frozen=True, slots=True)
class Style:
    font_style: str = "normal"
    font_weight: str = "normal"
    font_variant: str = "normal"
    text_decoration: frozenset[str] = frozenset()
    vertical_align: str = "baseline"

    @property
    def italic(self) -> bool:
        return self.font_style == "italic"

    @property
    def bold(self) -> bool:
        return self.font_weight == "bold"


@dataclass(slots=True)
class _Decl:
    value: str
    important: bool
    specificity: tuple[int, int, int]
    order: int


def _norm(prop: str, value: str) -> str:
    v = value.strip().lower()
    match prop:
        case "font-style":
            return "italic" if v in {"italic", "oblique"} or v.startswith("oblique") else v
        case "font-weight":
            if v in {"bold", "bolder"} or (v.isdigit() and int(v) >= 600):
                return "bold"
            return "normal" if v not in {"inherit"} else v
        case "font-variant" | "font-variant-caps":
            return (
                "small-caps" if "small-caps" in v else ("inherit" if v == "inherit" else "normal")
            )
        case "vertical-align":
            return v if v in {"super", "sub", "inherit"} else "baseline"
        case _:
            return v


def _declarations(content: list[tinycss2.ast.Node]) -> Iterator[tuple[str, str, bool]]:
    for decl in tinycss2.parse_blocks_contents(content, skip_whitespace=True, skip_comments=True):
        if decl.type != "declaration":
            continue
        yield decl.lower_name, tinycss2.serialize(decl.value).strip(), bool(decl.important)


def parse_inline_style(style: str) -> list[tuple[str, str, bool]]:
    return list(_declarations(tinycss2.parse_component_value_list(style)))


def _expand(name: str, value: str) -> Iterator[tuple[str, str]]:
    """Map shorthand/longhand names onto the tracked properties."""
    if name in {"font-style", "font-weight", "vertical-align"}:
        yield name, value
    elif name in {"font-variant", "font-variant-caps"}:
        yield "font-variant", value
    elif name in {"text-decoration", "text-decoration-line"}:
        yield "text-decoration", value
    elif name == "font":
        words = value.lower().split()
        yield "font-style", "italic" if {"italic", "oblique"} & set(words) else "normal"
        bold = any(w in {"bold", "bolder"} or (w.isdigit() and int(w) >= 600) for w in words)
        yield "font-weight", "bold" if bold else "normal"
        yield "font-variant", "small-caps" if "small-caps" in words else "normal"


# A pseudo-declaration added by rules that may or may not apply (``@media (min-width: …)``):
# it is not a tracked property, so a span matched by such a rule counts as uncertain and is kept.
UNCERTAIN = "-yomiflow-uncertain"


def _media_applies(prelude: list[tinycss2.ast.Node]) -> bool | None:
    """True for all/screen, False for print/speech only, None when it depends on the device."""
    queries = [q.strip().lower() for q in tinycss2.serialize(prelude).split(",") if q.strip()]
    verdicts: list[bool | None] = []
    for q in queries:
        q = q.removeprefix("only ").strip()
        if q.startswith("not "):
            verdicts.append(None)
        elif q in {"all", "screen"}:
            verdicts.append(True)
        elif "(" in q:
            media_type = q.split("(", 1)[0].replace("and", "").strip()
            verdicts.append(None if media_type in {"", "all", "screen"} else False)
        else:
            verdicts.append(False)  # print, speech, …
    if True in verdicts or not verdicts:
        return True
    return None if None in verdicts else False


def _style_rules(
    rules: Iterable[tinycss2.ast.Node], certain: bool = True
) -> Iterator[tuple[tinycss2.ast.QualifiedRule, bool]]:
    """Qualified rules, including those nested in @media; ``certain`` = applies on screen."""
    for rule in rules:
        if rule.type == "qualified-rule":
            yield rule, certain
        elif rule.type == "at-rule" and rule.lower_at_keyword == "media" and rule.content:
            applies = _media_applies(rule.prelude)
            if applies is False:
                continue
            inner = tinycss2.parse_rule_list(rule.content, skip_whitespace=True, skip_comments=True)
            yield from _style_rules(inner, certain and applies is True)


@lru_cache(maxsize=4)  # the documents of a book share their stylesheets
def _matcher(stylesheets: tuple[str, ...]) -> cssselect2.Matcher:
    matcher = cssselect2.Matcher()
    order = 0
    for css in stylesheets:
        top = tinycss2.parse_stylesheet(css, skip_whitespace=True, skip_comments=True)
        for rule, certain in _style_rules(top):
            try:
                selectors = cssselect2.compile_selector_list(rule.prelude)
            except cssselect2.SelectorError:
                continue
            decls = list(_declarations(rule.content))
            if not decls:
                continue
            if not certain:
                decls.append((UNCERTAIN, "1", False))
            order += 1
            for sel in selectors:
                matcher.add_selector(sel, (order, decls))
    return matcher


class StyleResolver:
    """Cascade of a fixed list of stylesheets over one document."""

    def __init__(self, stylesheets: Iterable[str]) -> None:
        self._matcher = _matcher(tuple(stylesheets))

    def declared(self, wrapper: cssselect2.ElementWrapper) -> dict[str, str]:
        """Winning declared value per property for one element (UA < author < inline)."""
        el = wrapper.etree_element
        winners: dict[str, _Decl] = {}

        def offer(
            name: str, value: str, important: bool, spec: tuple[int, int, int], o: int
        ) -> None:
            cur = winners.get(name)
            cand = _Decl(value, important, spec, o)
            if cur is None or (cand.important, cand.specificity, cand.order) >= (
                cur.important,
                cur.specificity,
                cur.order,
            ):
                winners[name] = cand

        local = etree.QName(el).localname if isinstance(el.tag, str) else ""
        for name, value in _UA.get(local, {}).items():
            offer(name, value, False, (-1, 0, 0), 0)
        for spec, _, pseudo, (order, decls) in self._matcher.match(wrapper):
            if pseudo is not None:
                continue
            for name, value, important in decls:
                offer(name, value, important, spec, order)
        if style := el.get("style"):
            for name, value, important in parse_inline_style(style):
                offer(name, value, important, (1000, 0, 0), 10**9)
        return {name: d.value for name, d in winners.items()}

    def compute(
        self, tree: etree._ElementTree
    ) -> dict[etree._Element, tuple[Style, dict[str, str]]]:
        """Effective :class:`Style` and raw declarations for every element of ``tree``."""
        result: dict[etree._Element, tuple[Style, dict[str, str]]] = {}
        root = cssselect2.ElementWrapper.from_xml_root(tree)
        for wrapper in root.iter_subtree():
            el = wrapper.etree_element
            parent = el.getparent()
            parent_style = result[parent][0] if parent is not None and parent in result else Style()
            declared = self.declared(wrapper)
            result[el] = (_cascade(parent_style, declared), declared)
        return result


def _cascade(parent: Style, declared: dict[str, str]) -> Style:
    values: dict[str, str] = {}
    for name, raw in declared.items():
        for prop, value in _expand(name, raw):
            values[prop] = value
    style = parent.font_style
    if "font-style" in values:
        v = _norm("font-style", values["font-style"])
        style = parent.font_style if v == "inherit" else v
    weight = parent.font_weight
    if "font-weight" in values:
        v = _norm("font-weight", values["font-weight"])
        weight = parent.font_weight if v == "inherit" else v
    variant = parent.font_variant
    if "font-variant" in values:
        v = _norm("font-variant", values["font-variant"])
        variant = parent.font_variant if v == "inherit" else v
    # text-decoration is not inherited, but it propagates visually to descendants.
    deco = set(parent.text_decoration)
    if "text-decoration" in values:
        words = set(values["text-decoration"].lower().split())
        deco |= words & {"underline", "line-through", "overline"}
    valign = "baseline"
    if "vertical-align" in values:
        v = _norm("vertical-align", values["vertical-align"])
        valign = parent.vertical_align if v == "inherit" else v
    return Style(style, weight, variant, frozenset(deco), valign)


_MAX_IMPORT_DEPTH = 5


@lru_cache(maxsize=16)
def _imported(css: str) -> tuple[str, ...]:
    """What the @import rules of ``css`` that may apply on screen point to."""
    hrefs: list[str] = []
    for rule in tinycss2.parse_stylesheet(css, skip_whitespace=True, skip_comments=True):
        if rule.type != "at-rule" or rule.lower_at_keyword != "import":
            continue
        target = next((t for t in rule.prelude if t.type in {"url", "string"}), None)
        if target is None and (fn := next((t for t in rule.prelude if t.type == "function"), None)):
            target = next((a for a in fn.arguments if a.type == "string"), None)
        if target is None:
            continue
        rest = rule.prelude[rule.prelude.index(target) + 1 :] if target in rule.prelude else []
        if rest and _media_applies(rest) is False:
            continue
        hrefs.append(str(target.value))
    return tuple(hrefs)


def _with_imports(
    book: EpubBook, css: str, base: str, seen: frozenset[str], depth: int = 0
) -> list[str]:
    """``css`` preceded by the sheets it @imports (cascade order), cycles and depth bounded."""
    sheets: list[str] = []
    for href in _imported(css):
        path = resolve_href(base, href)
        if path in seen or depth >= _MAX_IMPORT_DEPTH or not book.has(path):
            continue
        text = book.read_bytes(path).decode("utf-8", errors="replace")
        sheets += _with_imports(book, text, path, seen | {path}, depth + 1)
    return [*sheets, css]


def document_stylesheets(book: EpubBook, doc_path: str, tree: etree._ElementTree) -> list[str]:
    """CSS texts that apply to a document, in cascade order (``<link>``, ``<style>``, @import)."""
    sheets: list[str] = []
    head = tree.getroot().find(f"{XHTML}head")
    if head is None:
        return sheets
    for el in head:
        if el.tag == f"{XHTML}link" and "stylesheet" in (el.get("rel") or "").lower().split():
            href = el.get("href")
            if not href:
                continue
            path = resolve_href(doc_path, href)
            if book.has(path):
                text = book.read_bytes(path).decode("utf-8", errors="replace")
                sheets += _with_imports(book, text, path, frozenset({path}))
            else:
                logger.warning("%s trỏ tới stylesheet không có: %s", doc_path, path)
        elif el.tag == f"{XHTML}style":
            sheets += _with_imports(book, el.text or "", doc_path, frozenset())
    return sheets


# Vertical and right-to-left layout of a Japanese book, rewritten for a Vietnamese one (ADR-0018):
# ``writing-mode`` (with the -epub-/-webkit- prefixes and the old tb-rl values) becomes
# horizontal, and line breaking that suits Japanese but splits Vietnamese words mid-word
# (``word-break: break-all``, ``line-break: anywhere``) becomes normal. Anything else
# Japanese-specific (``text-combine-upright``, ``text-orientation``, emphasis marks) is harmless
# in horizontal text and stays. Text substitution keeps every other byte of the sheet as it was.
_VERTICAL = re.compile(
    r"(?P<prop>(?<![\w-])(?:-(?:epub|webkit|moz|ms)-)?writing-mode\s*:\s*)"
    r"(?P<value>vertical-rl|vertical-lr|sideways-rl|sideways-lr|tb-rl|tb-lr|tb)\b",
    re.IGNORECASE,
)
_BREAK_ALL = re.compile(
    r"(?P<prop>(?<![\w-])(?:-(?:epub|webkit)-)?(?:word-break\s*:\s*(?=break-all)"
    r"|line-break\s*:\s*(?=anywhere)))(?P<value>break-all|anywhere)\b",
    re.IGNORECASE,
)


def horizontal_css(text: str) -> tuple[str, int]:
    """``text`` with vertical writing and Japanese line breaking turned off; (text, changes)."""
    out, n = _VERTICAL.subn(lambda m: m.group("prop") + "horizontal-tb", text)
    out, k = _BREAK_ALL.subn(lambda m: m.group("prop") + "normal", out)
    return out, n + k


def make_horizontal(book: EpubBook) -> int:
    """Rewrite a vertical, right-to-left book for horizontal left-to-right reading: stylesheets,
    ``<style>`` elements, ``style`` attributes and the OPF. Returns how many places changed."""
    changed = book.set_left_to_right()
    for item in book.manifest.values():
        if item.media_type == "text/css" and book.has(item.path):
            # surrogateescape: a sheet in another encoding (Shift_JIS) round-trips byte for byte.
            text = book.read_bytes(item.path).decode("utf-8", errors="surrogateescape")
            new, n = horizontal_css(text)
            if n:
                book.write_bytes(item.path, new.encode("utf-8", errors="surrogateescape"))
                changed += n
    docs = [i.path for i in book.manifest.values() if i.is_xhtml and book.has(i.path)]
    for path in docs:
        tree = book.side_document(path)
        for el in tree.iter() if tree is not None else ():
            if not isinstance(el.tag, str):
                continue
            if el.tag == f"{XHTML}style" and el.text:
                el.text, n = horizontal_css(el.text)
                changed += n
            style = el.get("style")
            if style:
                new, n = horizontal_css(style)
                if n:
                    el.set("style", new)
                    changed += n
    if changed:
        logger.info("chuyển %d thiết lập chữ dọc / phải sang trái thành chữ ngang", changed)
    return changed


@dataclass
class CleanupReport:
    inline_before: int = 0
    inline_after: int = 0
    unwrapped: int = 0
    merged: int = 0
    toggled_upright: int = 0
    kept_uncertain: int = 0
    per_document: dict[str, tuple[int, int]] = field(default_factory=dict)

    def add(self, other: CleanupReport, path: str) -> None:
        self.inline_before += other.inline_before
        self.inline_after += other.inline_after
        self.unwrapped += other.unwrapped
        self.merged += other.merged
        self.toggled_upright += other.toggled_upright
        self.kept_uncertain += other.kept_uncertain
        self.per_document[path] = (other.inline_before, other.inline_after)


def _local(el: etree._Element) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _count_inline(body: etree._Element) -> int:
    return sum(
        1 for el in body.iter() if isinstance(el.tag, str) and _local(el) in _UNWRAPPABLE | set(_UA)
    )


def unwrap(el: etree._Element) -> None:
    """Replace ``el`` by its content, keeping text and tail in place."""
    parent = el.getparent()
    if parent is None:
        return
    # Neighbours, never positions: looking a position up walks every sibling, which made a page
    # of 16,000 lines take half a minute.
    before = el.getprevious()
    children = list(el)

    def append_text(after: etree._Element | None, text: str) -> None:
        if not text:
            return
        if after is None:
            parent.text = (parent.text or "") + text
        else:
            after.tail = (after.tail or "") + text

    tail = el.tail or ""
    append_text(before, el.text or "")
    for child in children:
        el.addprevious(child)  # moves the child with its tail
    parent.remove(el)
    append_text(children[-1] if children else before, tail)


def _is_neutral(name: str, value: str) -> bool:
    allowed = _NEUTRAL_VALUES.get(name)
    return allowed is not None and value.strip().lower() in allowed


def clean_document(book: EpubBook, doc_path: str) -> CleanupReport:
    """Unwrap meaningless spans, merge identical neighbours, make nested italics upright."""
    tree = book.document(doc_path)
    report = CleanupReport()
    body = tree.getroot().find(f"{XHTML}body")
    if body is None:
        return report
    report.inline_before = _count_inline(body)
    resolver = StyleResolver(document_stylesheets(book, doc_path, tree))
    computed = resolver.compute(tree)

    # Typographic convention: emphasis inside italic text is set upright.
    for el, (style, declared) in computed.items():
        parent = el.getparent()
        if parent is None or parent not in computed or not _declares_italic(declared):
            continue
        if computed[parent][0].italic and style.italic:
            existing = (el.get("style") or "").strip().rstrip(";")
            el.set("style", f"{existing}; font-style: normal" if existing else "font-style: normal")
            report.toggled_upright += 1
            computed[el] = (
                _cascade(computed[parent][0], {**declared, "font-style": "normal"}),
                declared,
            )

    for el in list(body.iter()):
        if _local(el) not in _UNWRAPPABLE or el not in computed:
            continue
        parent = el.getparent()
        if parent is None or parent not in computed:
            continue
        style, declared = computed[el]
        if any(a not in _KEEP_ATTRS_IGNORED for a in el.attrib):
            continue
        if style != computed[parent][0]:
            continue
        extra = {
            n: v
            for n, v in declared.items()
            if not any(True for _ in _expand(n, v)) and not _is_neutral(n, v)
        }
        if extra:
            report.kept_uncertain += 1
            continue
        unwrap(el)
        report.unwrapped += 1

    report.merged = _merge_adjacent(body)
    report.inline_after = _count_inline(body)
    return report


def _declares_italic(declared: dict[str, str]) -> bool:
    for name, value in declared.items():
        for prop, v in _expand(name, value):
            if prop == "font-style" and _norm(prop, v) == "italic":
                return True
    return False


def _merge_adjacent(body: etree._Element) -> int:
    merged = 0
    for parent in list(body.iter()):
        a = parent[0] if len(parent) else None
        while a is not None and (b := a.getnext()) is not None:
            same = (
                isinstance(a.tag, str)
                and a.tag == b.tag
                and _local(a) in _UNWRAPPABLE | {"i", "em", "b", "strong"}
                and dict(a.attrib.items()) == dict(b.attrib.items())
                and "id" not in a.attrib
                and not (a.tail or "")
            )
            if not same:
                a = b
                continue
            if len(a):
                last = a[-1]
                last.tail = (last.tail or "") + (b.text or "")
            else:
                a.text = (a.text or "") + (b.text or "")
            for child in list(b):
                a.append(child)
            a.tail = b.tail
            parent.remove(b)
            merged += 1
    return merged


def clean_book(book: EpubBook) -> CleanupReport:
    total = CleanupReport()
    for item in book.spine_documents():
        total.add(clean_document(book, item.path), item.path)
    logger.info(
        "span cleanup: inline %d -> %d (unwrapped %d, merged %d, upright %d, kept %d)",
        total.inline_before,
        total.inline_after,
        total.unwrapped,
        total.merged,
        total.toggled_upright,
        total.kept_uncertain,
    )
    return total
