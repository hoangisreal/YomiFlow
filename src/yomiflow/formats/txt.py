"""Plain-text novels → a minimal EPUB 3 the normal pipeline can import (ADR-0002).

Decoding never guesses silently: BOM, then strict UTF-8, then ``charset-normalizer``; a weak
guess raises :class:`EncodingError` so the user picks ``--encoding`` instead of importing mojibake.
Chapters are found by combining signals (a short line standing alone between blank lines, a
heading pattern, chapter numbers that go up), not by one regex, so a sentence that happens to
start with "Chapter" inside a paragraph does not split the book.
"""

from __future__ import annotations

import codecs
import hashlib
import html
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from charset_normalizer import from_bytes

from yomiflow.errors import coded
from yomiflow.formats.errors import EncodingError, FormatError
from yomiflow.segment.placeholder import XML_BAD

_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# charset-normalizer's chaos ratio: above this the "best" guess is still mostly noise.
MAX_CHAOS = 0.2
_COMMON = (
    "cp1252",
    "cp1258",
    "cp932",
    "shift_jis",
    "euc_jp",
    "gb18030",
    "gbk",
    "big5",
    "euc_kr",
    "cp1251",
    "latin_1",
)


# Windows-1258 stores Vietnamese as a base letter plus a combining tone byte. Read as cp1252 or
# cp1250 those bytes become Ð/ð/Þ/Ò/ì…, which charset-normalizer finds plausible enough
# (test report 2026-12-15: "ðoòc", "trõÌi", imported without a word).
# Evidence is a toned letter (base + cp1258 tone byte composed) or đ/ư: ă and ơ alone are
# Portuguese ã/õ read through cp1258 ("não" → "năo").
_VI_LETTER = re.compile(f"[đĐưƯ{chr(0x1EA0)}-{chr(0x1EF9)}]")
# Only Latin code pages share cp1258's letters; a Cyrillic or Greek guess is never Vietnamese.
_WESTERN = frozenset(
    {"cp1250", "cp1252", "cp1254", "cp850", "iso8859-1", "iso8859-2", "iso8859-9", "iso8859-15"}
    | {"mac-latin2", "mac-roman", "mac-iceland"}
)
# cp1258's đ/Đ/tilde/₫ bytes in a Western code page: Icelandic letters, never in EN/VI novels.
_ICELANDIC = re.compile("[ðÐþÞ]")
VI_WORD_SHARE = 0.2


def _text(data: bytes, encoding: str) -> str:
    return _composed(data.decode(encoding), encoding)


def _composed(text: str, encoding: str) -> str:
    if codecs.lookup(encoding).name == "cp1258":
        # Composed like typed Vietnamese, or "chuyện" stays e + two marks and no search,
        # glossary or QA check matches it.
        text = unicodedata.normalize("NFC", text)
    return _newlines(text)


def _as_vietnamese(data: bytes, guess: str) -> str | None:
    """The cp1258 reading of bytes a Western code page was guessed for, if it is Vietnamese."""
    try:
        text = _text(data, "cp1258")
    except UnicodeDecodeError:
        return None
    words = re.findall(r"[^\W\d_]+", text)
    vi = sum(1 for w in words if _VI_LETTER.search(w))
    if words and (vi / len(words) >= VI_WORD_SHARE or (vi and _ICELANDIC.search(guess))):
        return text
    return None


@dataclass(frozen=True, slots=True)
class Decoded:
    text: str
    encoding: str
    guessed: bool  # True when charset-normalizer had to guess (shown in the import preview)


def decode(data: bytes, encoding: str | None = None) -> Decoded:
    """Bytes → text without ``errors="replace"``: a wrong explicit encoding raises too."""
    if encoding:
        try:
            return Decoded(_text(data, encoding), encoding, guessed=False)
        except (UnicodeDecodeError, LookupError) as exc:
            raise coded(
                EncodingError(f"không đọc được tệp bằng mã {encoding!r}: {exc}"),
                "text_decode_failed",
                encoding=encoding,
                reason=str(exc),
            ) from exc
    for bom, name in _BOMS:
        if data.startswith(bom):
            return Decoded(_newlines(data.decode(name)), name, guessed=False)
    try:
        return Decoded(_newlines(data.decode("utf-8")), "utf-8", guessed=False)
    except UnicodeDecodeError:
        pass
    matches = [m for m in from_bytes(data) if m.chaos <= MAX_CHAOS]
    if not matches:
        raise coded(
            EncodingError(
                "không nhận ra bảng mã của tệp văn bản; hãy chọn bảng mã (vd. --encoding cp1252)"
            ),
            "text_encoding_unknown",
        )
    # Close chaos scores do not tell cp1252 from mac_latin2 on plain Western prose (measured:
    # 0.12 vs 0.03 on French text, mac_latin2 wrong); light-novel TXT is English, Vietnamese,
    # Japanese or Chinese, so a common encoding among the plausible ones wins.
    rank = {name: i for i, name in enumerate(_COMMON)}
    pick = min(matches, key=lambda m: (rank.get(m.encoding, len(rank)), m.chaos))
    if codecs.lookup(pick.encoding).name in _WESTERN:
        vi = _as_vietnamese(data, str(pick))
        if vi is not None:
            return Decoded(vi, "cp1258", guessed=True)
    return Decoded(_composed(str(pick), pick.encoding), pick.encoding, guessed=True)


def _newlines(text: str) -> str:
    # Old DOS files end with \x1a; left in, the generated XHTML is not well-formed.
    return XML_BAD.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))


# ------------------------------------------------------------------ chapters
_NUM_WORDS = {
    w: i
    for i, w in enumerate(
        [
            *("one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
            *("eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen"),
            *("eighteen", "nineteen", "twenty"),
        ],
        start=1,
    )
}
_CHAPTER = re.compile(
    r"^(?:chapter|chương|chuong|episode|part|act|volume|book|phần|quyển)\s*[.:#-]?\s*"
    r"(?P<num>\d+|[ivxlc]+|" + "|".join(_NUM_WORDS) + r")\b(?:\s*[.:\-–—]\s*.*|\s+.*)?$",
    re.IGNORECASE,
)
_CJK_CHAPTER = re.compile(
    r"^第\s*(?P<num>[0-9０-９一二三四五六七八九十百千]+)\s*[章話话回幕部巻卷]"
)
_SPECIAL = re.compile(
    r"^(?:prologue|epilogue|interlude|afterword|intermission|side story|extra|"
    r"mở đầu|lời mở đầu|phần kết|lời bạt|ngoại truyện|"
    # Only the bare word, a separator + subtitle, or a number: "Extra helpings were served…"
    # in a file without blank lines is prose, not a heading.
    r"プロローグ|エピローグ|あとがき|幕間|序章|終章)(?:\s*[:.\-–—]\s*.*|\s+\d+\b.*)?$",
    re.IGNORECASE,
)
_PART = re.compile(r"^(?:part|act|volume|book|phần|quyển|tập)\b|^第.+[部巻卷]", re.IGNORECASE)
_SCENE_BREAK = re.compile(r"^\s*(?:[*＊◇◆○●□■☆★#~=\-–—•·]\s*){3,}$")
MAX_HEADING_CHARS = 80


@dataclass(slots=True)
class TxtChapter:
    title: str
    blocks: list[str] = field(default_factory=list)  # paragraphs; "" marks a scene break


def _roman(s: str) -> int | None:
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100}
    total, prev = 0, 0
    for ch in reversed(s.lower()):
        v = vals.get(ch)
        if v is None:
            return None
        total += -v if v < prev else v
        prev = max(prev, v)
    return total


_CJK_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}


def _cjk_number(s: str) -> int | None:
    s = s.translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _CJK_DIGITS:
            cur = _CJK_DIGITS[ch]
        elif ch in "十百千":
            total += (cur or 1) * {"十": 10, "百": 100, "千": 1000}[ch]
            cur = 0
        else:
            return None
    return total + cur


def heading_number(line: str) -> int | None:
    """Chapter number of a heading line, 0 for prologue-like headings, None for prose."""
    text = line.strip()
    if not text or len(text) > MAX_HEADING_CHARS:
        return None
    if m := _CHAPTER.match(text):
        raw = m.group("num").lower()
        if raw.isdigit():
            return int(raw)
        return _NUM_WORDS.get(raw) or _roman(raw)
    if m := _CJK_CHAPTER.match(text):
        return _cjk_number(m.group("num"))
    if _SPECIAL.match(text):
        return 0
    return None


# Hard-wrapped files (Project Gutenberg wraps at ~70) break paragraphs into lines; a file whose
# long lines all stop near one width is wrapped, and a line well short of it ends a paragraph.
MAX_WRAP_WIDTH = 100
_WRAP_SHORT = 0.6


_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯＀-￯]")
# Wrapped only with real evidence: many blank-separated blocks that are mostly several lines
# long. One paragraph per line — with blank lines between, or only around headings — is the
# common LN shape, and its paragraphs must never be glued together (format review, 2026-12-10).
_MIN_BLOCKS = 5
_WRAP_FULL = 0.75
_MIN_FULL_SHARE = 0.85


def _wrap_width(lines: list[str]) -> int | None:
    filled = [ln for ln in lines if ln]
    if len(filled) < 20:
        return None
    if sum(1 for ln in filled if _CJK.search(ln)) > len(filled) // 4:
        return None  # CJK text is not hard-wrapped by width, and joins need no spaces
    sizes: list[int] = []  # lines per blank-separated block
    run = 0
    for ln in [*lines, ""]:
        if ln:
            run += 1
        elif run:
            sizes.append(run)
            run = 0
    sizes.sort()
    # Median block of ≥ 2 lines: a file with blank lines only around headings has a few huge
    # blocks and many one-line heading blocks, so its median is 1.
    if len(sizes) < _MIN_BLOCKS or sizes[len(sizes) // 2] < 2:
        return None
    if max(sizes) > 40:  # a paragraph is never 40 wrapped lines: these are line-per-paragraph
        return None
    lengths = sorted(len(ln) for ln in filled)
    p90 = lengths[int(len(lengths) * 0.9)]
    if p90 > MAX_WRAP_WIDTH:
        return None
    # The decisive sign: a line followed by another line of its block was cut because it was
    # full, so nearly all of them sit near the width. Paragraph-per-line prose mixes short
    # dialogue with long narration there.
    inner = [len(ln) for i, ln in enumerate(lines) if ln and i + 1 < len(lines) and lines[i + 1]]
    full = sum(1 for n in inner if n >= p90 * _WRAP_FULL)
    if not inner or full < len(inner) * _MIN_FULL_SHARE:
        return None
    return p90


def _paragraphs(text: str) -> list[tuple[str, bool]]:
    """(paragraph, stands alone) pairs.

    One paragraph per line is the common shape; a hard-wrapped file is unwrapped first.
    "Stands alone" means a single-line paragraph with blank lines (or the file edges) on both
    sides — the strongest sign of a heading.
    """
    lines = [" ".join(raw.split()) for raw in text.split("\n")]
    width = _wrap_width(lines)
    out: list[tuple[str, bool]] = []
    buf: list[str] = []
    start = 0

    def flush(end: int) -> None:
        if not buf:
            return
        before = start == 0 or not lines[start - 1]
        after = end >= len(lines) or not lines[end]
        out.append((" ".join(buf), len(buf) == 1 and before and after))
        buf.clear()

    for i, line in enumerate(lines):
        if not line:
            flush(i)
            continue
        if not buf:
            start = i
        buf.append(line)
        # Unwrapped files: every line is a paragraph. Wrapped: a short line ends one. A
        # heading only counts at the start of a block: "Extra care was taken…" wrapped onto
        # its own line is prose.
        if (
            width is None
            or len(line) < width * _WRAP_SHORT
            or (len(buf) == 1 and heading_number(line) is not None)
        ):
            flush(i + 1)
    flush(len(lines))
    return out


def split_chapters(text: str, *, fallback_title: str = "Chương 1") -> list[TxtChapter]:
    """Paragraphs grouped under detected headings; no heading at all → one chapter."""
    paras = _paragraphs(text)
    dense = _dense(paras)  # once: per candidate it made hostile input quadratic
    candidates = [
        (i, n)
        for i, (p, alone) in enumerate(paras)
        if (n := heading_number(p)) is not None and (alone or dense)
    ]
    # A part heading right before a chapter heading ("Part 2" / "Chapter 1") prefixes that
    # chapter's title and restarts the chapter numbers.
    parts: dict[int, str] = {}
    following = {i for i, _n in candidates}
    for i, _n in candidates:
        if _PART.match(paras[i][0]) and i + 1 in following:
            parts[i + 1] = paras[i][0]
    candidates = [(i, n) for i, n in candidates if i + 1 not in parts]
    heads = _select(_with_body(candidates, len(paras)), set(parts))
    chapters: list[TxtChapter] = []
    head_at = {i for i, _n in heads}
    current: TxtChapter | None = None
    for i, (p, _alone) in enumerate(paras):
        if i + 1 in parts and i + 1 in head_at:
            continue  # folded into the next title
        if i in head_at:
            current = TxtChapter(title=f"{parts[i]} — {p}" if i in parts else p)
            chapters.append(current)
            continue
        if current is None:
            # Text before the first heading (title page, author's note) keeps its own chapter.
            current = TxtChapter(title=fallback_title if not heads else "Mở đầu")
            chapters.append(current)
        if _SCENE_BREAK.match(p):
            if current.blocks and current.blocks[-1] != "":
                current.blocks.append("")
            continue
        current.blocks.append(p)
    for ch in chapters:
        while ch.blocks and ch.blocks[-1] == "":
            ch.blocks.pop()
    return [ch for ch in chapters if ch.blocks or ch.title]


def _dense(paras: list[tuple[str, bool]]) -> bool:
    """A one-paragraph-per-line file has no blank lines: headings cannot "stand alone" there."""
    return not any(alone for _p, alone in paras)


def _with_body(candidates: list[tuple[int, int]], total: int) -> list[tuple[int, int]]:
    """Drop headings with no paragraph before the next one: a table of contents at the top.

    Otherwise TOC entries "Chapter 1…N" claim the numbers first and the real headings are
    then out of sequence, so the whole book fell into one chapter.
    """
    out = []
    for k, (i, n) in enumerate(candidates):
        nxt = candidates[k + 1][0] if k + 1 < len(candidates) else total
        if nxt - i > 1:
            out.append((i, n))
    return out


def _select(candidates: list[tuple[int, int]], restarts: set[int]) -> list[tuple[int, int]]:
    """Headings whose numbers form the longest increasing run, per part.

    The longest run, not the first: a TOC entry that survived ``_with_body`` ("Chapter 3"
    before a credit line) would otherwise claim the top number and push every real chapter
    out, and a quoted "Chapter 2" inside chapter 7 is still left out. Number 0
    (prologue/afterword) may appear anywhere; a part heading (``restarts``) starts a new run.
    """
    out: list[tuple[int, int]] = []
    group: list[tuple[int, int]] = []
    for item in candidates:
        if item[0] in restarts and group:
            out += _longest_increasing(group)
            group = []
        group.append(item)
    return sorted(out + _longest_increasing(group))


def _longest_increasing(group: list[tuple[int, int]]) -> list[tuple[int, int]]:
    numbered = [(i, n) for i, n in group if n > 0]
    # Patience sorting, O(n log n): tails[k] = index into ``numbered`` ending a run of k+1.
    tails: list[int] = []
    prev = [-1] * len(numbered)
    for k, (_i, n) in enumerate(numbered):
        lo, hi = 0, len(tails)
        while lo < hi:
            mid = (lo + hi) // 2
            if numbered[tails[mid]][1] < n:
                lo = mid + 1
            else:
                hi = mid
        prev[k] = tails[lo - 1] if lo else -1
        if lo == len(tails):
            tails.append(k)
        else:
            tails[lo] = k
    keep: list[tuple[int, int]] = []
    k = tails[-1] if tails else -1
    while k >= 0:
        keep.append(numbered[k])
        k = prev[k]
    return [*keep, *((i, n) for i, n in group if n == 0)]


# ------------------------------------------------------------------ EPUB writer
_CONTAINER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
    '  <rootfiles><rootfile full-path="OEBPS/content.opf" '
    'media-type="application/oebps-package+xml"/></rootfiles>\n</container>\n'
)
_CSS = (
    "p { margin: 0; text-indent: 1.5em; }\n"
    "h1 { text-align: center; margin: 1em 0; }\n"
    "hr.scene { border: none; margin: 1em 0; text-align: center; }\n"
)
# A fixed time keeps the bytes (and so the sha256 duplicate check) stable across imports.
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def _entry(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, _FIXED_TIME)
    info.create_system = 3  # ZipInfo uses 0 on Windows: same book, different bytes per OS
    return info


def _xhtml(title: str, body: str, lang: str) -> str:
    t = html.escape(title)
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{lang}" xml:lang="{lang}">\n<head>\n  <title>{t}</title>\n'
        '  <link rel="stylesheet" type="text/css" href="../Styles/style.css"/>\n</head>\n'
        f"<body>\n{body}\n</body>\n</html>\n"
    )


def _chapter_body(ch: TxtChapter) -> str:
    parts = [f"<h1>{html.escape(ch.title)}</h1>"]
    for block in ch.blocks:
        parts.append('<hr class="scene"/>' if block == "" else f"<p>{html.escape(block)}</p>")
    return "\n".join(parts)


def write_epub(out_path: Path, chapters: list[TxtChapter], *, title: str, lang: str = "en") -> Path:
    """A deterministic EPUB 3: same chapters → same bytes."""
    digest = hashlib.sha256(
        "\x1e".join(f"{c.title}\x1f" + "\x1f".join(c.blocks) for c in chapters).encode()
    ).hexdigest()
    files = [(f"ch{i:03d}.xhtml", ch) for i, ch in enumerate(chapters, start=1)]
    manifest = "\n".join(
        f'    <item id="c{i:03d}" href="Text/{name}" media-type="application/xhtml+xml"/>'
        for i, (name, _ch) in enumerate(files, start=1)
    )
    spine = "\n".join(f'    <itemref idref="c{i:03d}"/>' for i in range(1, len(files) + 1))
    opf = (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="uid">urn:yomiflow:txt:{digest[:32]}</dc:identifier>\n'
        f"    <dc:title>{html.escape(title)}</dc:title>\n"
        f"    <dc:language>{lang}</dc:language>\n"
        '    <meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>\n'
        "  </metadata>\n  <manifest>\n"
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" '
        'properties="nav"/>\n'
        '    <item id="css" href="Styles/style.css" media-type="text/css"/>\n'
        f"{manifest}\n  </manifest>\n  <spine>\n{spine}\n  </spine>\n</package>\n"
    )
    toc = "\n".join(
        f'      <li><a href="Text/{name}">{html.escape(ch.title)}</a></li>' for name, ch in files
    )
    nav = (
        '<?xml version="1.0" encoding="utf-8"?>\n<!DOCTYPE html>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" '
        f'lang="{lang}" xml:lang="{lang}">\n<head><title>{html.escape(title)}</title></head>\n'
        f'<body>\n  <nav epub:type="toc" id="toc">\n    <ol>\n{toc}\n    </ol>\n  </nav>\n'
        "</body>\n</html>\n"
    )
    entries = [
        ("META-INF/container.xml", _CONTAINER),
        ("OEBPS/content.opf", opf),
        ("OEBPS/nav.xhtml", nav),
        ("OEBPS/Styles/style.css", _CSS),
        *((f"OEBPS/Text/{name}", _xhtml(ch.title, _chapter_body(ch), lang)) for name, ch in files),
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as zf:
        # OCF: mimetype first and stored; fixed timestamps keep the archive reproducible.
        zf.writestr(_entry("mimetype"), "application/epub+zip", zipfile.ZIP_STORED)
        for name, text in entries:
            zf.writestr(_entry(name), text, zipfile.ZIP_DEFLATED)
    return out_path


def txt_to_epub(
    data: bytes,
    out_path: Path,
    *,
    title: str,
    encoding: str | None = None,
    lang: str = "en",
) -> tuple[Path, Decoded, list[TxtChapter]]:
    decoded = decode(data, encoding)
    chapters = split_chapters(decoded.text)
    if not any(ch.blocks for ch in chapters):
        raise coded(FormatError("tệp văn bản trống"), "text_empty")
    return write_epub(out_path, chapters, title=title, lang=lang), decoded, chapters
