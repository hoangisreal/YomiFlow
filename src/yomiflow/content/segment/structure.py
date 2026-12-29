"""Blocks, utterances, scenes and chapters of a book.

Segmentation must be deterministic: the same prepared EPUB always yields the same segments in the
same order, because export re-segments the source and matches segments by (document, index, hash).
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field

from lxml import etree

from yomiflow.content.epub.book import EpubBook, ManifestItem
from yomiflow.content.epub.css import Style, StyleResolver, document_stylesheets
from yomiflow.content.epub.markup import XHTML, text_of
from yomiflow.content.segment.placeholder import EPUB_TYPE, Skeleton, build_skeleton, local_name
from yomiflow.shared.source_lang import JA_SCRIPT, SourceLang, strip_ruby

logger = logging.getLogger(__name__)

LEAF_BLOCKS = frozenset(
    {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "td", "th", "dt", "dd", "figcaption", "caption"}
)
CONTAINER_BLOCKS = frozenset(
    {"div", "blockquote", "aside", "section", "article", "header", "footer"}
)
BLOCK_LEVEL = (
    LEAF_BLOCKS
    | CONTAINER_BLOCKS
    | frozenset({"ul", "ol", "dl", "table", "tr", "tbody", "thead", "tfoot", "figure", "hr", "pre"})
    | frozenset({"nav", "main", "body", "hgroup", "address", "details", "summary"})
)
# Blocks whose own text was never translated before LOOSE_BLOCKS_VERSION: they are containers too.
_LATE_CONTAINERS = frozenset({"address", "details", "figure", "hgroup", "main", "summary"})
_SKIP = frozenset({"script", "style", "svg", "math", "code", "nav"})
_HEADINGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
# Dinkus/ornament glyphs used as scene breaks (full-width variants are intended).
_BREAK_TEXT = re.compile(r"^[\s*＊◇◆○●☆★◊♦•·~～\-–—#=_+⁂❖❦❧♢♤♧♡]+$")  # noqa: RUF001
_BREAK_CLASS = re.compile(r"(break|scene|separator|divider|ornament|dinkus|asterism)", re.I)
# Word processors turn the apostrophe of a clipped word ("'cause", "'em", "rock 'n' roll") into an
# opening quote. It opens speech only when a closing quote follows before the next opening one.
_ELISION = (
    r"n’|(?i:cause|em|til|till|tis|twas|twere|bout|round|fore|kay|nuff|cept|nother|course|sup"
    r"|fraid|neath|gainst)\b(?:[^’‘]|’(?=\w))*(?:‘|$)"
)
# British-style ‘…’ speech: a ’ followed by a letter is an apostrophe (don’t), not the close.
# Public: QA counts a translation's speech with the same pattern, or the two counts disagree.
SPEECH_QUOTES = re.compile(
    r"“[^”]*”?|\"[^\"]*\"?|「[^」]*」?|『[^』]*』?|‘(?!" + _ELISION + r")(?:[^’]|’(?=\w))*’?"
)

# Version of span cleanup + balance_tags + segmentation. Export matches stored segments by
# (document, index, hash), so any change to their output must bump this; the fingerprint test in
# tests/content/segment/test_segment.py fails until it is bumped.
# 2: @media/@import CSS; 3: loose text beside blocks; 4: footnote <aside> text,
# loose text in <li>/<td>/<dd>, ‘single-quoted’ speech; 5: malformed XHTML keeps a bare "&" and
# a block start closes an open <p> (test report 2026-12-15); 6: an HTML comment or processing
# instruction makes no (empty) segment (release audit 2026-12-15); 7: a paragraph past
# SEGMENT_MAX_CHARS is cut into sentence runs; 8: script/style inside prose copied whole;
# 9: Japanese sources (ADR-0018: ruby as text, 「」 speech, 。 sentence ends). English output is
# unchanged (same fingerprint); the bump marks volumes made before Japanese existed, which
# export re-stamps once every segment matches; 10: text past SEGMENT_MAX_CHARS that has no block
# of its own, or only <br/> between its lines, is cut too, and a giant <center>/<font> around
# blocks is walked (it was one line that failed on every run). Shorter text is segmented as
# before, and a page without xmlns or named in another letter case is read at all; 11: text of
# <address>, <pre> (one segment per line) and loose text in <figure>, <main>… is segmented; a
# document the spine lists twice is read once (it could not be imported before).
PIPELINE_VERSION = 11
# The first versions with the rules above. Export falls back to the older rules for a volume
# imported before them, so its paid translation still finds its place: a giant segment that is
# cut now, or lines whose number shifts because a segment appeared above them.
LINE_CUTS_VERSION = 10
LOOSE_BLOCKS_VERSION = 11

# A paragraph longer than this is cut into sentence runs (spans inside the same <p>): one line
# past the output limit could not be halved and failed on every run (release audit 2026-12-15).
SEGMENT_MAX_CHARS = 2_000
_SENTENCE_END = re.compile(r"(?<=[.!?…])[\"”’»)\]]*\s+")
# Japanese is ~4x denser per character (one kana or kanji is about one token): the same output
# budget allows a shorter paragraph. Sentences end at 。！？ (and … before a closing bracket),
# with no space after them.
SEGMENT_MAX_CHARS_JA = 600
_SENTENCE_END_JA = re.compile(r"(?:[。！？!?]+|…+(?=[」』）)]))[」』）)〉》】]*")
# Japanese speech is 「…」 (『…』 inside it); a 『…』 alone in narration is a title or a term, so
# only a block that is wholly 『…』 (a voice on the phone, telepathy) is speech, and a block wholly
# in （…） is an inner thought.
_JA_SPEECH = re.compile(r"「[^」]*」?")
_JA_WHOLE_VOICE = re.compile(r"^『[^』]*』$")
_JA_WHOLE_THOUGHT = re.compile(r"^[（(][^（）()]*[）)]$")

# Rough English token estimate; `estimate.py` uses ratios measured on real runs instead.
CHARS_PER_TOKEN = 4.0
SESSION_TOKEN_CAP = 11_000
# A merged chapter stops growing here (~120k chars, the Phase 1 map window): a sparse TOC
# must not fold a whole volume into one chapter, which would truncate prescan input.
MERGE_TOKEN_CAP = 30_000


def estimate_tokens(text: str, lang: str = "en") -> int:
    if lang == "ja":
        # A kana or kanji is about one token; the Latin rest (names, numbers) as English.
        cjk = len(JA_SCRIPT.findall(text))
        return max(1, cjk + round((len(text) - cjk) / CHARS_PER_TOKEN))
    return max(1, round(len(text) / CHARS_PER_TOKEN))


def source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class Utterance:
    index: int  # 1-based within the segment: id "p12#2"
    text: str
    kind: str  # "speech" | "thought"


@dataclass(slots=True)
class Segment:
    doc_path: str
    index: int  # position inside its document
    kind: str  # "heading" | "text"
    skeleton: Skeleton
    element: etree._Element
    utterances: list[Utterance] = field(default_factory=list)

    @property
    def text(self) -> str:
        return self.skeleton.text

    @property
    def flat_text(self) -> str:
        """The plain text as one line, as the labels of a table of contents are compared."""
        return " ".join(self.skeleton.plain.split())

    @property
    def hash(self) -> str:
        return source_hash(self.skeleton.text)


@dataclass(slots=True)
class Scene:
    segments: list[Segment] = field(default_factory=list)
    lang: SourceLang = "en"

    @property
    def tokens(self) -> int:
        return sum(estimate_tokens(s.skeleton.plain, self.lang) for s in self.segments)


@dataclass(slots=True)
class Chapter:
    doc_path: str
    title: str
    scenes: list[Scene] = field(default_factory=list)

    @property
    def segments(self) -> list[Segment]:
        return [s for sc in self.scenes for s in sc.segments]

    @property
    def tokens(self) -> int:
        return sum(sc.tokens for sc in self.scenes)


def split_utterances(
    plain: str, *, monologue: bool = False, lang: SourceLang = "en"
) -> list[Utterance]:
    """Quoted speech inside a block, numbered from 1; a whole-italic block is one thought."""
    if lang == "ja":
        return _split_utterances_ja(plain, monologue=monologue)
    found = [
        m.group(0) for m in SPEECH_QUOTES.finditer(plain) if any(c.isalpha() for c in m.group(0))
    ]
    if found:
        return [Utterance(i, q, "speech") for i, q in enumerate(found, start=1)]
    if monologue:
        return [Utterance(1, plain, "thought")]
    return []


def _split_utterances_ja(plain: str, *, monologue: bool) -> list[Utterance]:
    text = plain.strip()
    if _JA_WHOLE_VOICE.match(text) and any(c.isalpha() for c in text):
        return [Utterance(1, text, "speech")]
    found = [m.group(0) for m in _JA_SPEECH.finditer(text) if any(c.isalpha() for c in m.group(0))]
    if found:
        return [Utterance(i, q, "speech") for i, q in enumerate(found, start=1)]
    if (monologue or _JA_WHOLE_THOUGHT.match(text)) and any(c.isalpha() for c in text):
        return [Utterance(1, text, "thought")]
    return []


def _is_break(el: etree._Element) -> bool:
    name = local_name(el)
    if name == "hr":
        return True
    if name not in LEAF_BLOCKS | CONTAINER_BLOCKS:
        return False
    text = text_of(el).strip()
    if any(c.isalpha() or c.isdigit() for c in text):
        return False
    if text and _BREAK_TEXT.match(text):
        return True
    cls = (el.get("class") or "") + " " + (el.get(EPUB_TYPE) or "")
    has_img = any(local_name(d) in {"img", "image"} for d in el.iter())
    return bool(_BREAK_CLASS.search(cls)) and (not text or has_img)


def _has_block_child(el: etree._Element) -> bool:
    return any(local_name(d) in BLOCK_LEVEL for d in el.iterdescendants() if isinstance(d.tag, str))


def _has_words(el: etree._Element) -> bool:
    for node in el.iter():
        if local_name(node) in {"rt", "rp"}:
            continue
        # A comment's or processing instruction's own text is never shown (`<!-- page 12 -->`);
        # the prose after it (its tail) is.
        if isinstance(node.tag, str) and node.text and any(c.isalpha() for c in node.text):
            return True
        if node is not el and node.tail and any(c.isalpha() for c in node.tail):
            return True
    return False


def _whole_italic(
    el: etree._Element, styles: dict[etree._Element, tuple[Style, dict[str, str]]]
) -> bool:
    """True when every letter of the block is rendered in italic (inner monologue)."""
    block_italic = styles[el][0].italic if el in styles else False
    if block_italic:
        return False  # an all-italic block style (letters, epigraphs) is not a monologue marker

    def letters(node: etree._Element, italic: bool) -> tuple[int, int]:
        it = styles[node][0].italic if node in styles else italic
        total = sum(c.isalpha() for c in (node.text or ""))
        slanted = total if it else 0
        for child in node:
            t, s = letters(child, it)
            total += t
            slanted += s
            tail = sum(c.isalpha() for c in (child.tail or ""))
            total += tail
            slanted += tail if it else 0
        return total, slanted

    total, slanted = letters(el, False)
    return total > 0 and slanted == total


def _is_block(node: etree._Element) -> bool:
    return isinstance(node.tag, str) and local_name(node) in BLOCK_LEVEL | _SKIP


def _wrap_loose_runs(
    el: etree._Element, limit: int | None = None, holders: set[etree._Element] | None = None
) -> list[etree._Element]:
    """Wrap each run of loose text (+ its inline elements) between block children in a <span>.

    Text sitting directly in a container next to block children has no block of its own, so
    it was never translated. An unattributed span changes nothing visible and gives the
    run an element to segment and to apply the translation to. Deterministic: export repeats
    it on the same DOM.

    In a run longer than ``limit``, an inline element that holds blocks (a whole chapter inside
    ``<center>`` or ``<font>``) ends the run instead of joining it, and is added to ``holders``
    for the caller to walk.
    """
    wrappers: list[etree._Element] = []
    apart = _giant_holders(el, limit) if limit is not None and holders is not None else set()
    if holders is not None:
        holders |= apart

    def ends_run(node: etree._Element) -> bool:
        return node in apart or _is_block(node)

    def wrap(
        text: str | None, nodes: list[etree._Element], after: etree._Element | None
    ) -> str | None:
        letters = any(c.isalpha() for c in text or "") or any(
            _has_words(n) or any(c.isalpha() for c in n.tail or "") for n in nodes
        )
        if not letters:
            return text
        span = etree.Element(f"{XHTML}span")
        span.text = text
        for n in nodes:
            span.append(n)  # moves the node with its tail
        # Next to its neighbour, not by number: finding the number walks every sibling, which
        # made a page of 16,000 paragraphs take half a minute.
        if after is None:
            el.insert(0, span)
        else:
            after.addnext(span)
        wrappers.append(span)
        return None

    children = list(el)
    run: list[etree._Element] = []
    i = 0
    while i < len(children) and not ends_run(children[i]):
        run.append(children[i])
        i += 1
    el.text = wrap(el.text, run, None)
    while i < len(children):
        block = children[i]
        i += 1
        run = []
        while i < len(children) and not ends_run(children[i]):
            run.append(children[i])
            i += 1
        tail, block.tail = block.tail, None
        block.tail = wrap(tail, run, block)
    return wrappers


def _wrap_pre_lines(el: etree._Element) -> list[etree._Element]:
    """Wrap each worded line of a ``<pre>`` in a <span>: a segment's text has its white space
    folded, so the line breaks and the indents, which are the layout here, stay outside. Code
    (``<code>``) is left alone."""
    items: list[str | etree._Element] = [el.text or ""]
    for child in list(el):
        tail, child.tail = child.tail, None
        items += [child, tail or ""]
        el.remove(child)
    el.text = None
    lines: list[list[str | etree._Element]] = [[]]
    for it in items:
        if isinstance(it, str):
            for part in re.findall(r"\n|[^\n]+", it):
                if part == "\n":
                    lines += [[part], []]
                else:
                    lines[-1].append(part)
        elif local_name(it) in _SKIP:
            lines += [[it], []]
        else:
            lines[-1].append(it)
    out: list[str | etree._Element] = []
    spans: list[etree._Element] = []
    for line in lines:
        worded = any(
            any(c.isalpha() for c in it) if isinstance(it, str) else _has_words(it) for it in line
        )
        code = any(not isinstance(it, str) and local_name(it) in _SKIP for it in line)
        if code or not worded:
            out += line
            continue
        lead = trail = ""
        if isinstance(first := line[0], str):
            line[0] = first.lstrip()
            lead = first[: len(first) - len(line[0])]
        if isinstance(last := line[-1], str):
            line[-1] = last.rstrip()
            trail = last[len(line[-1]) :]
        span = etree.Element(f"{XHTML}span")
        _refill(span, line)
        out += [lead, span, trail]
        spans.append(span)
    _refill(el, out)
    return spans


def _item_text(item: str | etree._Element) -> str:
    """The text of one inline item; a comment or processing instruction shows none."""
    if isinstance(item, str):
        return item
    return text_of(item) if isinstance(item.tag, str) else ""


def _giant_holders(el: etree._Element, limit: int) -> set[etree._Element]:
    """Inline children of ``el`` that hold blocks, in the loose runs longer than ``limit``."""
    found: set[etree._Element] = set()
    run: list[etree._Element] = []
    size = len(el.text or "")
    for child in [*el, None]:
        if child is None or _is_block(child):
            if size > limit:
                found.update(n for n in run if isinstance(n.tag, str) and _has_block_child(n))
            run, size = [], len(child.tail or "") if child is not None else 0
            continue
        run.append(child)
        size += len(_item_text(child)) + len(child.tail or "")
    return found


def _split_long(
    el: etree._Element, lang: SourceLang = "en", *, line_cuts: bool = True
) -> list[etree._Element]:
    """Wrap sentence runs of a too-long block in unattributed spans (nothing visible changes).

    Runs break only between sentences in the block's own text (never inside an inline child),
    each kept under SEGMENT_MAX_CHARS where the sentences allow; the space between two runs
    stays outside both spans, so translated runs do not run together. Deterministic: export
    repeats it on the same DOM. [] = nothing to split.

    A run still too long (one sentence per ``<br/>`` line leaves no other place to cut) is cut
    after a ``<br/>``; ``line_cuts=False`` is how volumes imported before
    LINE_CUTS_VERSION were segmented.
    """
    items: list[str | etree._Element] = []
    ends = _SENTENCE_END_JA if lang == "ja" else _SENTENCE_END
    limit = SEGMENT_MAX_CHARS_JA if lang == "ja" else SEGMENT_MAX_CHARS

    def text(t: str | None) -> None:
        if not t:
            return
        end = 0
        for m in ends.finditer(t):
            items.append(t[end : m.end()])
            end = m.end()
        if end < len(t):
            items.append(t[end:])

    text(el.text)
    el.text = None  # held in items now; _refill puts it back exactly once
    for child in el:
        tail, child.tail = child.tail, None
        items.append(child)
        text(tail)
    runs: list[list[str | etree._Element]] = [[]]
    size = 0
    ja_depth = {"「": 0, "『": 0, "（": 0}
    split_at: int | None = None
    for it in items:
        n = len(_item_text(it))
        starts_sentence = isinstance(it, str) and (
            not runs[-1] or (isinstance(runs[-1][-1], str) and _ends_sentence(runs[-1][-1], lang))
        )
        at_top = not any(ja_depth.values())
        if runs[-1] and size + n > limit:
            if lang != "ja":
                if starts_sentence:
                    runs.append([])
                    size = 0
            elif starts_sentence and at_top:
                runs.append([])
                size = 0
                split_at = None
            elif split_at is not None:
                # Prefer cutting at the last sentence end outside Japanese brackets so a quote
                # stays intact unless it alone exceeds the limit.
                tail_run = runs[-1][split_at:]
                del runs[-1][split_at:]
                runs.append(tail_run)
                size = sum(len(_item_text(x)) for x in tail_run)
                split_at = None
                if size + n > limit and starts_sentence:
                    runs.append([])
                    size = 0
            elif starts_sentence:
                runs.append([])
                size = 0
        elif lang == "ja" and runs[-1] and starts_sentence and at_top:
            split_at = len(runs[-1])
        runs[-1].append(it)
        size += n
        if lang == "ja":
            _track_ja_depth(ja_depth, _item_text(it))
    if line_cuts:
        runs = [piece for run in runs for piece in _cut_at_line_breaks(run, limit, lang)]
    if len(runs) < 2:
        _refill(el, items)  # the tails taken out above go back
        inner = _only_wrapper(el) if line_cuts else None
        return _split_long(inner, lang) if inner is not None else []
    el.text = None
    for child in list(el):
        el.remove(child)
    spans = []
    for run in runs:
        span = etree.SubElement(el, f"{XHTML}span")
        _refill(span, run)
        last = span[-1] if len(span) else None
        body = (last.tail if last is not None else span.text) or ""
        gap = body[len(body.rstrip()) :]
        if gap:
            if last is not None:
                last.tail = body.rstrip() or None
            else:
                span.text = body.rstrip()
            span.tail = gap
        spans.append(span)
    return spans


def _cut_at_line_breaks(
    run: list[str | etree._Element], limit: int, lang: SourceLang
) -> list[list[str | etree._Element]]:
    """Group the ``<br/>`` lines of a run longer than ``limit`` into runs that fit it.

    The ``<br/>`` stays at the end of its line, inside the run: between two runs it would be a
    child of the paragraph the bilingual export cannot pair. Japanese brackets are not cut
    open unless the quote alone passes the limit.
    """

    def length(items: list[str | etree._Element]) -> int:
        return sum(len(_item_text(it)) for it in items)

    if length(run) <= limit:
        return [run]
    lines: list[list[str | etree._Element]] = [[]]
    broken = False  # a <br/> ended the line; blank lines after it still belong to it
    for it in run:
        is_break = not isinstance(it, str) and local_name(it) == "br"
        if broken and not is_break and not (isinstance(it, str) and not it.strip()):
            lines.append([])
            broken = False
        lines[-1].append(it)
        broken = broken or is_break
    pieces: list[list[str | etree._Element]] = [[]]
    size = 0
    depth = {"「": 0, "『": 0, "（": 0}
    for line in lines:
        n = length(line)
        words = any(c.isalpha() for it in line for c in _item_text(it))  # "* * *" is no segment
        may_cut = words and (not any(depth.values()) or size > limit)
        if pieces[-1] and size + n > limit and may_cut:
            pieces.append([])
            size = 0
        pieces[-1] += line
        size += n
        if lang == "ja":
            _track_ja_depth(depth, "".join(_item_text(x) for x in line))
    return pieces


def _only_wrapper(el: etree._Element) -> etree._Element | None:
    """The inline element that holds all of ``el``'s text in <br/> lines (``<font>`` around a
    whole chapter): the place to cut is inside it."""
    if len(el) != 1 or (el.text or "").strip() or (el[0].tail or "").strip():
        return None
    child = el[0]
    if not isinstance(child.tag, str) or not any(local_name(d) == "br" for d in child.iter()):
        return None
    return child


_JA_CLOSE = {"」": "「", "』": "『", "）": "（"}


def _track_ja_depth(counts: dict[str, int], text: str) -> None:
    for ch in text:
        if ch in counts:
            counts[ch] += 1
        elif (opener := _JA_CLOSE.get(ch)) is not None and counts[opener] > 0:
            counts[opener] -= 1


def _ends_sentence(text: str, lang: SourceLang) -> bool:
    """True when a piece cut by the sentence pattern ends a sentence (not a text's last bit)."""
    if lang == "ja":
        ends = [m.end() for m in _SENTENCE_END_JA.finditer(text)]
        return bool(ends) and ends[-1] == len(text)
    return text[-1:].isspace()


def _refill(el: etree._Element, items: list[str | etree._Element]) -> None:
    """Put text and elements back into ``el`` in order (text goes to .text or a .tail)."""
    last: etree._Element | None = None
    for it in items:
        if isinstance(it, str):
            if last is None:
                el.text = (el.text or "") + it
            else:
                last.tail = (last.tail or "") + it
        else:
            el.append(it)
            last = it


def segment_document(
    book: EpubBook,
    item: ManifestItem,
    lang: SourceLang = "en",
    *,
    line_cuts: bool = True,
    loose_blocks: bool = True,
) -> list[list[Segment]]:
    """Segments of one spine document grouped into scenes (break markers start a new scene).

    ``lang`` "ja" (ADR-0018): ruby becomes text, sentences end at 。, speech is 「…」.
    ``line_cuts=False``: the rules before LINE_CUTS_VERSION; ``loose_blocks=False``: before
    LOOSE_BLOCKS_VERSION."""
    containers = CONTAINER_BLOCKS | _LATE_CONTAINERS if loose_blocks else CONTAINER_BLOCKS
    ruby_inline = lang == "ja"
    limit = SEGMENT_MAX_CHARS_JA if lang == "ja" else SEGMENT_MAX_CHARS
    tree = book.document(item.path)
    body = tree.getroot().find(f"{XHTML}body")
    if body is None:
        return []
    styles = StyleResolver(document_stylesheets(book, item.path, tree)).compute(tree)
    scenes: list[list[Segment]] = [[]]
    count = 0

    loose: set[etree._Element] = set()
    holders: set[etree._Element] = set()  # inline elements walked like containers

    def wrap(el: etree._Element) -> None:
        if line_cuts:
            loose.update(_wrap_loose_runs(el, limit, holders))
        else:
            loose.update(_wrap_loose_runs(el))

    def add(child: etree._Element, kind: str, *, monologue: bool) -> None:
        nonlocal count
        sk = build_skeleton(child, ruby_inline=ruby_inline)
        seg = Segment(item.path, count, kind, sk, child)
        seg.utterances = split_utterances(sk.plain, monologue=monologue, lang=lang)
        scenes[-1].append(seg)
        count += 1

    def add_runs(child: etree._Element) -> bool:
        """The sentence runs of a too-long block as segments; False when it is not cut."""
        if len(text_of(child)) <= limit:
            return False
        runs = _split_long(child, lang, line_cuts=line_cuts)
        monologue = bool(runs) and _whole_italic(child, styles)
        for span in runs:
            add(span, "text", monologue=monologue)
        return bool(runs)

    def visit(el: etree._Element) -> None:
        for child in list(el):
            if not isinstance(child.tag, str):
                continue
            name = local_name(child)
            if name in _SKIP:
                continue
            if name == "pre":
                if loose_blocks:
                    loose.update(_wrap_pre_lines(child))
                    visit(child)
                continue
            if _is_break(child):
                if scenes[-1]:
                    scenes.append([])
                continue
            # A footnote <aside> is an ordinary container: a block-less one is one segment (its
            # text used to be skipped and shipped in English), one with blocks is walked below.
            if name in LEAF_BLOCKS | containers and not _has_block_child(child):
                if name in _HEADINGS:
                    if _has_words(child):
                        add(child, "heading", monologue=False)
                elif not add_runs(child) and _has_words(child):
                    add(child, "text", monologue=_whole_italic(child, styles))
                continue
            if child in loose:
                if not (line_cuts and add_runs(child)):
                    add(child, "text", monologue=_whole_italic(child, styles))
                continue
            # <li>/<td>/<dd> holding a block can carry loose text too (`<li>text<p>…</p></li>`).
            if name in containers | LEAF_BLOCKS or child in holders:
                wrap(child)
            visit(child)

    wrap(body)
    visit(body)
    return [s for s in scenes if s]


def _letters(el: etree._Element, *, tail: bool = False) -> int:
    """Letters ``el`` shows as prose: skipped subtrees, ruby glosses and note refs excluded."""
    n = 0
    skipped = local_name(el) in _SKIP | {"rt", "rp"} or "noteref" in (el.get(EPUB_TYPE) or "")
    if isinstance(el.tag, str) and not skipped:
        n += sum(c.isalpha() for c in el.text or "")
        for child in el:
            n += _letters(child, tail=True)
    if tail:
        n += sum(c.isalpha() for c in el.tail or "")
    return n


@dataclass(frozen=True, slots=True)
class CoverageGap:
    doc_path: str
    total: int  # letters in the document body; 0 = the file is missing or cannot be read
    missing: int  # letters outside every segment


# Japanese marks in a block with no letters ("「……」", a silent reply): such a block is no segment,
# so nothing translates it; export swaps its marks for the Vietnamese ones the prompt asks for
# (STYLE_GUIDE_JA), or a Vietnamese book would show Japanese brackets (ADR-0018).
_JA_MARKS = (
    ("！？", "?!"),
    ("？！", "?!"),
    ("……", "…"),
    ("「", "“"),
    ("」", "”"),
    ("『", "“"),
    ("』", "”"),
    ("！", "!"),
    ("？", "?"),
    ("。", "."),
    ("、", ","),
    ("（", "("),
    ("）", ")"),
)
_JA_MARK = re.compile("|".join(re.escape(a) for a, _ in _JA_MARKS))
_VI_MARK = dict(_JA_MARKS)


def vietnamese_marks(book: EpubBook) -> int:
    """Swap Japanese punctuation for Vietnamese in the blocks that have no letters (and so were
    never translated). Returns how many blocks changed."""

    def swap(text: str | None) -> str | None:
        return _JA_MARK.sub(lambda m: _VI_MARK[m.group(0)], text) if text else text

    changed = 0
    for item in book.spine_documents():
        body = book.document(item.path).getroot().find(f"{XHTML}body")
        if body is None:
            continue
        for el in body.iter():
            if (
                not isinstance(el.tag, str)
                or local_name(el) not in LEAF_BLOCKS | CONTAINER_BLOCKS
                or _has_block_child(el)
                or _has_words(el)
                or not _JA_MARK.search(text_of(el))
            ):
                continue
            el.text = swap(el.text)
            for node in el.iterdescendants():
                node.tail = swap(node.tail)
                if isinstance(node.tag, str):
                    node.text = swap(node.text)
            changed += 1
    return changed


def coverage_gaps(
    book: EpubBook, chapters: list[Chapter], *, tolerance: float = 0.01
) -> list[CoverageGap]:
    """Spine documents whose segments miss more than ``tolerance`` of the body's letters.

    Both sides use the same letter count on the same (cached) DOM, so footnote refs and ruby
    glosses cancel out; what remains is prose no segment will ever translate. A chapter the
    spine lists but the book does not hold is a gap too.
    """
    covered: dict[str, int] = {}
    for ch in chapters:
        for seg in ch.segments:
            covered[seg.doc_path] = covered.get(seg.doc_path, 0) + _letters(seg.element)
    nav_paths = {i.path for i in book.manifest.values() if "nav" in i.properties}
    gaps = [CoverageGap(path, 0, 0) for path in book.unreadable]
    for item in book.spine_documents():
        if item.path in nav_paths:
            continue
        root = book.document(item.path).getroot()
        body = root.find(f"{XHTML}body")
        # No <body> this reader knows: everything but the <head> is text nobody will translate.
        parts = [body] if body is not None else [c for c in root if local_name(c) != "head"]
        total = sum(_letters(part) for part in parts)
        missing = total - covered.get(item.path, 0)
        if missing > total * tolerance:
            gaps.append(CoverageGap(item.path, total, missing))
    return gaps


def _chapter_title(
    book_toc: dict[str, str], path: str, segments: list[Segment], lang: SourceLang = "en"
) -> str:
    if path in book_toc:
        raw = book_toc[path]
    else:
        raw = next((seg.skeleton.plain for seg in segments if seg.kind == "heading"), "")
        if not raw:
            raw = path.rsplit("/", 1)[-1]
    return strip_ruby(raw) if lang == "ja" else raw


def segment_book(
    book: EpubBook,
    *,
    cap: int = SESSION_TOKEN_CAP,
    lang: SourceLang = "en",
    line_cuts: bool = True,
    loose_blocks: bool = True,
) -> list[Chapter]:
    """Spine documents with prose become chapters; oversized scenes are cut.

    A document outside the TOC with no heading of its own continues the previous chapter:
    publishers split long chapters into several files, and translating them as separate
    chapters would cut the model's context mid-chapter. Segments keep their own ``doc_path``,
    so export still finds them by (document, position). ``line_cuts=False`` and
    ``loose_blocks=False``: the rules before LINE_CUTS_VERSION and LOOSE_BLOCKS_VERSION, for a
    volume imported with them.
    """
    toc: dict[str, str] = {}
    for entry in book.toc():
        toc.setdefault(entry.path, entry.label)
    nav_paths = {i.path for i in book.manifest.values() if "nav" in i.properties}
    chapters: list[Chapter] = []
    for item in book.spine_documents():
        if item.path in nav_paths:
            continue
        scenes = segment_document(book, item, lang, line_cuts=line_cuts, loose_blocks=loose_blocks)
        if not scenes:
            continue
        segments = [s for sc in scenes for s in sc]
        cut = [piece for sc in scenes for piece in cut_scene(Scene(sc, lang), cap)]
        continuation = (
            chapters
            and item.path not in toc
            and not any(s.kind == "heading" for s in segments)
            and chapters[-1].doc_path in toc
            and chapters[-1].tokens + sum(sc.tokens for sc in cut) <= MERGE_TOKEN_CAP
        )
        if continuation:
            chapters[-1].scenes.extend(cut)
            continue
        chapters.append(Chapter(item.path, _chapter_title(toc, item.path, segments, lang), cut))
    return chapters


def cut_scene(scene: Scene, cap: int = SESSION_TOKEN_CAP) -> list[Scene]:
    """Cut a scene above ``cap`` source tokens between segments."""
    if scene.tokens <= cap:
        return [scene]
    pieces: list[Scene] = []
    cur, size = Scene(lang=scene.lang), 0
    for seg in scene.segments:
        t = estimate_tokens(seg.skeleton.plain, scene.lang)
        if cur.segments and size + t > cap:
            pieces.append(cur)
            cur, size = Scene(lang=scene.lang), 0
        cur.segments.append(seg)
        size += t
    pieces.append(cur)
    return pieces


def split_parts(scenes: list[Scene], cap: int = SESSION_TOKEN_CAP) -> list[list[Scene]]:
    """Group consecutive scenes into sessions ("Phần 1/2") of at most ``cap`` source tokens."""
    parts: list[list[Scene]] = [[]]
    used = 0
    for scene in scenes:
        if parts[-1] and used + scene.tokens > cap:
            parts.append([])
            used = 0
        parts[-1].append(scene)
        used += scene.tokens
    return [p for p in parts if p]
