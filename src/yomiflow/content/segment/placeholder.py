"""Inline skeletons: turn a block's markup into text with numbered placeholders and back.

The model only ever sees ``Hello <t1>world</t1><t2/>``: ``<tN>…</tN>`` wraps a paired inline
element (its original opening tag, class and attributes are kept aside as a template), ``<tN/>``
stands for an atomic element copied verbatim (``<br>``, images, footnote refs, ruby annotations).
Applying a translation re-validates every placeholder before the block's DOM is touched.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from lxml import etree

from yomiflow.content.epub.markup import NS, XML_BAD

_WS = re.compile(r"[ \t\n\r\f]+")
_TAG = re.compile(r"<\s*(/?)\s*t(\d+)\s*(/?)\s*>")
_TAG_RUN = re.compile(r"(?:<\s*/?\s*t\d+\s*/?\s*>)+")
_OPENING, _CLOSING = "([{“‘«", ",.;:!?…)]}”’»"
EPUB_TYPE = f"{{{NS['epub']}}}type"

# Elements copied whole (the model never sees inside them).
_ATOMIC = frozenset(
    {"br", "img", "image", "wbr", "svg", "math", "rt", "rp", "object", "video", "audio", "input"}
    # Code, not prose: copied as is, never sent to the model (PIPELINE_VERSION 8).
    | {"script", "style", "noscript", "template"}
)


class PlaceholderError(ValueError):
    """A translation's placeholders do not match the source skeleton.

    ``problems`` is the engine's wording, for logs and QA. A message about a hand edit names
    ``tags`` instead, as the source writes them (``<t1>…</t1>``, ``<t2/>``); ``only_missing``:
    they are left out, none is in the wrong place.
    """

    def __init__(self, problems: list[str], *, tags: list[str], only_missing: bool) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems
        self.tags = tags
        self.only_missing = only_missing


@dataclass(frozen=True, slots=True)
class Token:
    id: int
    void: bool
    template: etree._Element
    parent: int  # enclosing pair token id, 0 = the block itself


@dataclass(slots=True)
class Skeleton:
    text: str
    tokens: dict[int, Token] = field(default_factory=dict)

    @property
    def plain(self) -> str:
        """Text without placeholders (for QA, utterance split, token estimates)."""
        return unescape(_WS.sub(" ", _TAG.sub("", self.text))).strip()


def local_name(el: etree._Element) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def unescape(text: str) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


# Private-use stand-ins for a "<" or ">" that is text, not part of a placeholder.
_LT, _GT = chr(0xE000), chr(0xE001)


def _outside_tags(text: str, change: Callable[[str], str]) -> str:
    out: list[str] = []
    pos = 0
    for m in _TAG.finditer(text):
        out += [change(text[pos : m.start()]), m.group()]
        pos = m.end()
    return "".join([*out, change(text[pos:])])


def to_searchable(text: str) -> str:
    """Stored text with its characters as the reader sees them, for find and replace: "&" is
    one character, not "&amp;", or replacing it leaves "amp;" behind. Placeholders stay."""
    return _outside_tags(text, lambda s: unescape(s).replace("<", _LT).replace(">", _GT))


def from_searchable(text: str) -> str:
    """The stored form of :func:`to_searchable` text, after a replacement."""
    return _outside_tags(text, lambda s: escape(s.replace(_LT, "<").replace(_GT, ">")))


def _is_atomic(el: etree._Element) -> bool:
    name = local_name(el)
    if name in _ATOMIC:
        return True
    if "noteref" in (el.get(EPUB_TYPE) or "").split():
        return True
    text = "".join(str(t) for t in el.itertext())
    # Elements with no words (empty anchors, bare numbers like footnote markers) carry no prose.
    return not any(ch.isalpha() for ch in text)


def _template(el: etree._Element, *, deep: bool) -> etree._Element:
    tpl = copy.deepcopy(el)
    if not deep:
        # Keep tag, attributes and namespace declarations; drop the content.
        for child in list(tpl):
            tpl.remove(child)
        tpl.text = None
    tpl.tail = None
    return tpl


_RUBY_SKIP = frozenset({"rt", "rp", "rtc"})
_RUBY_MEDIA = frozenset({"img", "image", "svg"})


def ruby_text(ruby: etree._Element) -> str:
    """A ``<ruby>`` as plain text for the model: ``｜base《reading》`` (Aozora Bunko notation,
    which models know), or the bare base when the annotation has no letters (emphasis dots,
    an empty ``<rt>``) or repeats the base. ADR-0018."""

    def base(el: etree._Element) -> str:
        out = [el.text or ""] if local_name(el) not in _RUBY_SKIP else []
        for child in el:
            if isinstance(child.tag, str) and local_name(child) not in _RUBY_SKIP:
                out.append(base(child))
            out.append(child.tail or "")
        return "".join(out)

    text = base(ruby)
    reading = "".join(
        "".join(str(t) for t in rt.itertext()) for rt in ruby.iter() if local_name(rt) == "rt"
    ).strip()
    if not any(c.isalpha() for c in reading) or reading == text.strip():
        return text
    return f"｜{text.strip()}《{reading}》"


def build_skeleton(block: etree._Element, *, ruby_inline: bool = False) -> Skeleton:
    """``ruby_inline`` (Japanese sources): a ``<ruby>`` becomes text, not a placeholder, so the
    translation replaces it and its reading never lands above Vietnamese words."""
    sk = Skeleton("")
    parts: list[str] = []

    def walk(el: etree._Element, parent_id: int) -> None:
        if el.text:
            parts.append(escape(el.text))
        for child in el:
            if not isinstance(child.tag, str):  # comments / PIs inside prose are dropped
                if child.tail:
                    parts.append(escape(child.tail))
                continue
            if (
                ruby_inline
                and local_name(child) == "ruby"
                and not any(local_name(d) in _RUBY_MEDIA for d in child.iter())
            ):
                parts.append(escape(ruby_text(child)))
                if child.tail:
                    parts.append(escape(child.tail))
                continue
            tid = len(sk.tokens) + 1
            if _is_atomic(child):
                sk.tokens[tid] = Token(tid, True, _template(child, deep=True), parent_id)
                parts.append(f"<t{tid}/>")
            else:
                sk.tokens[tid] = Token(tid, False, _template(child, deep=False), parent_id)
                parts.append(f"<t{tid}>")
                walk(child, tid)
                parts.append(f"</t{tid}>")
            if child.tail:
                parts.append(escape(child.tail))

    walk(block, 0)
    sk.text = _WS.sub(" ", "".join(parts)).strip()
    return sk


@dataclass(frozen=True, slots=True)
class _Node:
    kind: str  # "text" | "open" | "close" | "void"
    value: str
    tid: int = 0


def _lex(text: str) -> list[_Node]:
    nodes: list[_Node] = []
    pos = 0
    for m in _TAG.finditer(text):
        if m.start() > pos:
            nodes.append(_Node("text", unescape(text[pos : m.start()])))
        closing, num, selfclose = m.group(1), int(m.group(2)), m.group(3)
        kind = "void" if selfclose else ("close" if closing else "open")
        nodes.append(_Node(kind, m.group(0), num))
        pos = m.end()
    if pos < len(text):
        nodes.append(_Node("text", unescape(text[pos:])))
    return nodes


def validate(skeleton: Skeleton, translated: str) -> list[_Node]:
    """Check placeholders: all present once, right kind, well nested, same parents as source."""
    nodes = _lex(translated)
    problems: list[str] = []
    wrong: set[int] = set()

    def tag(tid: int) -> str:
        """The tag as the source writes it (``<t9>`` for one the source does not have)."""
        tok = skeleton.tokens.get(tid)
        if tok is None:
            return f"<t{tid}>"
        return f"<t{tid}/>" if tok.void else f"<t{tid}>…</t{tid}>"

    def refuse(tid: int, problem: str) -> None:
        wrong.add(tid)
        problems.append(problem)

    seen: set[int] = set()
    stack: list[int] = [0]
    for node in nodes:
        if node.kind == "text":
            continue
        tok = skeleton.tokens.get(node.tid)
        if tok is None:
            refuse(node.tid, f"unknown placeholder t{node.tid}")
            continue
        if node.kind in {"open", "void"}:
            if node.tid in seen:
                refuse(node.tid, f"duplicate placeholder t{node.tid}")
                continue
            seen.add(node.tid)
            if tok.void != (node.kind == "void"):
                refuse(node.tid, f"t{node.tid} must be written as {tag(node.tid)}")
                continue
            if tok.parent != stack[-1]:
                refuse(node.tid, f"t{node.tid} moved out of its enclosing placeholder")
            if node.kind == "open":
                stack.append(node.tid)
        else:  # close
            if stack[-1] != node.tid:
                refuse(node.tid, f"</t{node.tid}> closes the wrong placeholder")
                if node.tid in stack:
                    while stack[-1] != node.tid:
                        stack.pop()
                    stack.pop()
                continue
            stack.pop()
    if len(stack) > 1:
        problems.append("unclosed " + ", ".join(f"<t{t}>" for t in stack[1:]))
        wrong.update(stack[1:])
    missing = sorted(set(skeleton.tokens) - seen)
    if missing:
        problems.append("missing " + ", ".join(f"t{t}" for t in missing))
    if problems:
        bad = sorted(wrong.union(missing))
        raise PlaceholderError(problems, tags=[tag(t) for t in bad], only_missing=not wrong)
    return nodes


def apply_translation(block: etree._Element, skeleton: Skeleton, translated: str) -> None:
    """Replace the block's content by ``translated``; raises before touching the DOM if invalid."""
    # Soft breaks (\v, \f) read as spaces; other forbidden characters go, or lxml would refuse
    # the text after the block was already emptied.
    clean = XML_BAD.sub("", translated.replace("\v", " ").replace("\f", " "))
    nodes = validate(skeleton, _WS.sub(" ", clean).strip())
    for child in list(block):
        block.remove(child)
    block.text = None
    stack: list[etree._Element] = [block]

    def add_text(text: str) -> None:
        cur = stack[-1]
        if len(cur):
            last = cur[-1]
            last.tail = (last.tail or "") + text
        else:
            cur.text = (cur.text or "") + text

    for node in nodes:
        match node.kind:
            case "text":
                add_text(node.value)
            case "void":
                stack[-1].append(copy.deepcopy(skeleton.tokens[node.tid].template))
            case "open":
                el = copy.deepcopy(skeleton.tokens[node.tid].template)
                stack[-1].append(el)
                stack.append(el)
            case "close":
                stack.pop()


# A source line whose placeholders all sit outside its words: none, or a wrap of the whole line.
_OUTER = re.compile(
    r"((?:\s*<\s*/?\s*t\d+\s*/?\s*>)*\s*)(.*?)(\s*(?:<\s*/?\s*t\d+\s*/?\s*>\s*)*)", re.DOTALL
)


def mend(source_text: str, translated: str) -> str | None:
    """``translated`` with its placeholders put right, when the source leaves one way to do it.

    None when only a translator could say where a placeholder belongs. The words are never
    changed, so a line is not paid for again over a tag the source itself decides.
    """
    skeleton = skeleton_from_text(source_text)
    outer = _OUTER.fullmatch(source_text)
    if outer is not None and not _TAG.search(outer.group(2)):
        fixed = outer.group(1) + _without(translated, None).strip() + outer.group(3)
    else:
        used = {int(m.group(2)) for m in _TAG.finditer(translated)}
        unknown, missing = used - skeleton.tokens.keys(), skeleton.tokens.keys() - used
        if not unknown:
            return None
        # One tag under another number. With more tags in the source the others may be shifted
        # too, and renaming one of them would swap their formats without a word.
        if len(skeleton.tokens) == len(unknown) == len(missing) == 1:
            old, new = unknown.pop(), missing.pop()
            fixed = _TAG.sub(
                lambda m: (
                    f"<{m.group(1)}t{new}{m.group(3)}>" if int(m.group(2)) == old else m.group()
                ),
                translated,
            )
        else:
            fixed = _without(translated, unknown)
    try:
        validate(skeleton, fixed)
    except PlaceholderError:
        return None
    return fixed


def _without(text: str, ids: set[int] | None) -> str:
    """``text`` less these placeholders (None = all of them), without a gap where one stood."""

    def cut(run: re.Match[str]) -> str:
        before, after = text[: run.start()][-1:], text[run.end() :][:1]
        # An image or line break between two words or sentences was the only space they had.
        joins = not (before + " ")[0].isspace() and not (after + " ")[0].isspace()
        gap = " " if joins and before not in _OPENING and after not in _CLOSING else ""

        def one(m: re.Match[str]) -> str:
            nonlocal gap
            if ids is not None and int(m.group(2)) not in ids:
                return m.group()
            if not m.group(3):
                return ""
            space, gap = gap, ""
            return space

        return _TAG.sub(one, run.group())

    return re.sub(r" {2,}", " ", _TAG_RUN.sub(cut, text))


def skeleton_from_text(text: str) -> Skeleton:
    """Rebuild token kinds and nesting from a stored skeleton text (validation only).

    Templates are dummies: use :func:`build_skeleton` on the real block before applying.
    """
    sk = Skeleton(text)
    stack = [0]
    for node in _lex(text):
        if node.kind == "void":
            sk.tokens[node.tid] = Token(node.tid, True, etree.Element("t"), stack[-1])
        elif node.kind == "open":
            sk.tokens[node.tid] = Token(node.tid, False, etree.Element("t"), stack[-1])
            stack.append(node.tid)
        elif node.kind == "close" and len(stack) > 1:
            stack.pop()
    return sk
