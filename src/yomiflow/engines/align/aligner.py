"""Chapter and paragraph alignment between an English volume and its Vietnamese translation.

Pure Python and deterministic: a length-based dynamic programme in the style of Gale & Church
(1993), "A Program for Aligning Sentences in Bilingual Corpora", with a second, cheap signal
that suits light novels: names and numbers a translation keeps as they are ("Rin", "2025").
No model is called; the user decides afterwards what (if anything) is sent to one.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from yomiflow.content.formats.txt import heading_number
from yomiflow.shared.source_lang import strip_ruby

# Gale & Church's priors for bead types (1-1, 1-0/0-1, 2-1/1-2), as -log probabilities. A
# translator who merges or splits paragraphs is common in fan translations, dropping one is not.
_PRIOR = {
    (1, 1): -math.log(0.89),
    (1, 0): -math.log(0.0099 / 2),
    (0, 1): -math.log(0.0099 / 2),
    (2, 1): -math.log(0.089 / 2),
    (1, 2): -math.log(0.089 / 2),
}
# Variance of the length difference per character (G&C measured 6.8 for European pairs).
# Vietnamese adds diacritics and function words unevenly, so allow a little more.
_VARIANCE = 8.0
# Weight of the names-and-numbers signal against the length cost.
_ANCHOR_WEIGHT = 2.0
# Skipping a run of paragraphs (a scan lacks pages, a translator dropped a scene): dear to start,
# then per paragraph above what a true pair costs (~1), so well-paired text is never skipped.
_RUN_OPEN = 15.0
_RUN_STEP = 1.5
# Chapters: cost of leaving one unpaired (front matter, translator's notes, a missing chapter).
_CHAPTER_SKIP = 1.5
# Chapters whose lengths differ this much (log of the corrected ratio) are not the same text.
_CHAPTER_MAX_LOG = 1.0
_BAND_MIN = 40  # paragraph DP looks this far off the diagonals of the two ends
# Past this many cells (~10 s) it follows the proportional diagonal (i * m / n) instead, at most
# _BAND_MAX off it: a chapter of 3,000 paragraphs matched against half of them is O(n * m).
_MAX_CELLS = 1_500_000
_BAND_MAX = 100

# Characters before a capital that mean it opens a sentence, a quote or a clause.
_OPENERS = frozenset(".!?…“\"‘'-:(\u2013\u2014")
_NAME = re.compile(r"\b([A-Z][a-z]+)\b")
_NUMBER = re.compile(r"\b\d{2,}\b")


@dataclass(frozen=True, slots=True)
class Bead:
    """English paragraphs ``en`` correspond to Vietnamese paragraphs ``vi`` (indexes)."""

    en: tuple[int, ...]
    vi: tuple[int, ...]
    score: float  # 0..1: how sure the aligner is (0 for an unpaired paragraph)


@dataclass(frozen=True, slots=True)
class ChapterPair:
    en: int | None  # index into the English chapters
    vi: int | None  # index into the Vietnamese chapters


def anchors(text: str, *, lang: str = "en") -> frozenset[str]:
    """Capitalised words that do not open a sentence, and numbers: what a translation keeps.

    Sentence-initial capitals ("The", "Tôi") would match nothing across the two languages.
    For Japanese sources only numbers are shared: Latin names in Vietnamese never appear in kana.
    """
    found: set[str] = set(_NUMBER.findall(text))
    if lang == "ja":
        return frozenset(found)
    for m in _NAME.finditer(text):
        before = text[: m.start()].rstrip()
        # Opening a paragraph, a sentence or a quote: an ordinary word, not a name.
        if not before or before[-1] in _OPENERS:
            continue
        found.add(m.group(1))
    return frozenset(found)


def _similarity(a: frozenset[str], b: frozenset[str]) -> float | None:
    """Jaccard of two anchor sets; None when neither side has any (no evidence either way)."""
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


def _length_cost(l_en: int, l_vi: int, ratio: float) -> tuple[float, float]:
    """(-log P(length difference), z) for an English and a Vietnamese length."""
    mean = (l_en + l_vi / ratio) / 2
    if mean <= 0:
        return 0.0, 0.0
    z = (l_vi - l_en * ratio) / math.sqrt(mean * _VARIANCE * ratio)
    p = math.erfc(abs(z) / math.sqrt(2))
    return -math.log(max(p, 1e-12)), z


def _source_len(text: str, lang: str) -> int:
    return len(strip_ruby(text)) if lang == "ja" else len(text)


def _bounded(total_en: int, total_vi: int, *, lang: str = "en") -> float:
    """Vietnamese characters per source character, kept within sane bounds."""
    if total_en == 0 or total_vi == 0:
        return 1.0
    # Japanese prose runs ~3.2-5.5 Vietnamese chars per base char (ADR-0018).
    lo, hi = (1.0, 8.0) if lang == "ja" else (0.5, 3.0)
    return min(hi, max(lo, total_vi / total_en))


def _corridor(n: int, m: int) -> tuple[list[int], list[int]]:
    """First and last Vietnamese paragraph (0..m) looked at for each English one (0..n)."""
    # A text that lacks a whole run of paragraphs follows the start's diagonal (j = i) up to the
    # gap and the end's (j = i + m - n) after it: cover both and what lies between, wherever the
    # gap is.
    before, after = min(0, m - n) - _BAND_MIN, max(0, m - n) + _BAND_MIN
    rows = [(max(0, i + before), min(m, i + after)) for i in range(n + 1)]
    if sum(last - first + 1 for first, last in rows) > _MAX_CELLS:
        # Too much work for pure Python: assume the difference is spread over the chapter.
        band = max(_BAND_MIN, min(abs(n - m) + _BAND_MIN // 2, _BAND_MAX))
        centres = [int(i * m / n) for i in range(n + 1)]
        rows = [(max(0, c - band), min(m, c + band)) for c in centres]
    return [first for first, _last in rows], [last for _first, last in rows]


def align_paragraphs(
    en: Sequence[str], vi: Sequence[str], ratio: float | None = None, *, lang: str = "en"
) -> list[Bead]:
    """Gale-Church alignment of one chapter's paragraphs (1-1, 1-2, 2-1, 1-0, 0-1).

    ``ratio`` defaults to the chapter's own length ratio: one translator's wordiness varies
    across a book less than between books.
    """
    n, m = len(en), len(vi)
    if n == 0 or m == 0:
        return [Bead((i,), (), 0.0) for i in range(n)] + [Bead((), (j,), 0.0) for j in range(m)]
    len_en = [_source_len(t, lang) for t in en]
    len_vi = [len(t) for t in vi]
    anc_en = [anchors(t, lang=lang) for t in en]
    anc_vi = [anchors(t, lang=lang) for t in vi]
    # Counts this far apart: either the translator split or merged a lot, or a run of paragraphs
    # is missing on one side.
    uneven = abs(n - m) > _BAND_MIN // 2
    corridor = _corridor(n, m)

    def walk(c: float) -> tuple[float, list[tuple[int, int]]]:
        return _path(len_en, len_vi, anc_en, anc_vi, c, corridor, runs=uneven)

    c = ratio if ratio is not None else _bounded(sum(len_en), sum(len_vi), lang=lang)
    cost, moves = walk(c)
    if ratio is None and any(max(move) > 2 for move in moves):
        # With a run missing the totals say nothing about wordiness; the mean paragraph does.
        mean = _bounded(sum(len_en) * m, sum(len_vi) * n, lang=lang)
        other, other_moves = walk(mean)
        if other < cost:
            c, moves = mean, other_moves
    beads: list[Bead] = []
    i = j = 0
    for di, dj in moves:
        e, v = tuple(range(i, i + di)), tuple(range(j, j + dj))
        if e and v:
            score = _confidence(e, v, len_en, len_vi, anc_en, anc_vi, c)
            beads.append(Bead(e, v, score))
        else:
            beads += [Bead((x,), (), 0.0) for x in e] + [Bead((), (y,), 0.0) for y in v]
        i, j = i + di, j + dj
    return beads


def _path(
    len_en: list[int],
    len_vi: list[int],
    anc_en: list[frozenset[str]],
    anc_vi: list[frozenset[str]],
    ratio: float,
    corridor: tuple[list[int], list[int]],
    *,
    runs: bool,
) -> tuple[float, list[tuple[int, int]]]:
    """Cheapest way through both texts: (cost, moves as (English, Vietnamese) paragraphs taken).

    ``runs`` also allows a whole run of paragraphs to be skipped on one side for less than
    skipping each one costs (an affine gap); otherwise merges would swallow the run.
    """
    n, m = len(len_en), len(len_vi)
    inf = math.inf
    lo, hi = corridor
    # Only the corridor is stored (row i covers columns lo[i]..hi[i]), not the full
    # (n + 1) x (m + 1) table.
    cost: list[list[float]] = []
    back: list[list[tuple[int, int]]] = []

    def pair(i: int, j: int, di: int, dj: int) -> float:
        l1 = len_en[i - 1] if di == 1 else len_en[i - 1] + len_en[i - 2]
        l2 = len_vi[j - 1] if dj == 1 else len_vi[j - 1] + len_vi[j - 2]
        a = anc_en[i - 1] if di == 1 else anc_en[i - 1] | anc_en[i - 2]
        b = anc_vi[j - 1] if dj == 1 else anc_vi[j - 1] | anc_vi[j - 2]
        total = _PRIOR[(di, dj)] + _length_cost(l1, l2, ratio)[0]
        return total if not a and not b else total + _ANCHOR_WEIGHT * (1 - len(a & b) / len(a | b))

    # Cheapest state inside a run of skipped English paragraphs that ends at column j, and the
    # row where the run began.
    down: list[tuple[float, int]] = [(inf, 0)] * (m + 1)
    for i in range(n + 1):
        first, last = lo[i], hi[i]
        row = [inf] * (last - first + 1)
        moves = [(0, 0)] * (last - first + 1)
        across, across_from = inf, 0  # the same along the row, for Vietnamese ones
        for j in range(first, last + 1):
            if i == 0 and j == 0:
                row[0] = 0.0
                continue
            best, arg = inf, (0, 0)
            for di, dj in _PRIOR:
                pi, pj = i - di, j - dj
                if pi < 0 or pj < lo[pi] or pj > hi[pi]:
                    continue
                prev = row[pj - first] if di == 0 else cost[pi][pj - lo[pi]]
                if prev >= best:
                    continue
                total = prev + (pair(i, j, di, dj) if di and dj else _PRIOR[(di, dj)])
                # Ties go to the move listed first (1-1).
                if total < best:
                    best, arg = total, (di, dj)
            if runs:
                if i and lo[i - 1] <= j <= hi[i - 1]:
                    opened = cost[i - 1][j - lo[i - 1]] + _RUN_OPEN
                    going, begun = down[j]
                    down[j] = min((opened, i - 1), (going + _RUN_STEP, begun))
                    if down[j][0] < best:
                        best, arg = down[j][0], (i - down[j][1], 0)
                if j > first:
                    opened = row[j - 1 - first] + _RUN_OPEN
                    if opened < across + _RUN_STEP:
                        across, across_from = opened, j - 1
                    else:
                        across += _RUN_STEP
                    if across < best:
                        best, arg = across, (0, j - across_from)
            row[j - first], moves[j - first] = best, arg
        cost.append(row)
        back.append(moves)
    if cost[n][m - lo[n]] == inf:  # outside the corridor: everything unpaired, not a crash
        return inf, [(n, 0), (0, m)]
    out: list[tuple[int, int]] = []
    i, j = n, m
    while i or j:
        di, dj = back[i][j - lo[i]]
        out.append((di, dj))
        i, j = i - di, j - dj
    return cost[n][m - lo[n]], out[::-1]


def _confidence(
    e: tuple[int, ...],
    v: tuple[int, ...],
    len_en: list[int],
    len_vi: list[int],
    anc_en: list[frozenset[str]],
    anc_vi: list[frozenset[str]],
    ratio: float,
) -> float:
    if not e or not v:
        return 0.0
    _, z = _length_cost(sum(len_en[k] for k in e), sum(len_vi[k] for k in v), ratio)
    score = math.erfc(abs(z) / math.sqrt(2))
    sim = _similarity(
        frozenset().union(*(anc_en[k] for k in e)), frozenset().union(*(anc_vi[k] for k in v))
    )
    if sim is not None:
        score *= 0.5 + 0.5 * sim
    if len(e) + len(v) > 2:
        score *= 0.9  # a merge is right less often than a one-to-one pair
    return round(score, 3)


def _chapter_cost(
    en_len: int,
    vi_len: int,
    en_anc: Counter[str],
    vi_anc: Counter[str],
    en_no: int | None,
    vi_no: int | None,
    ratio: float,
) -> float:
    if en_len == 0 or vi_len == 0:
        return math.inf
    log = abs(math.log(vi_len / (en_len * ratio)))
    if log > _CHAPTER_MAX_LOG:
        return math.inf
    cost = 2 * log
    if en_anc or vi_anc:
        dot = sum(en_anc[k] * vi_anc[k] for k in en_anc.keys() & vi_anc.keys())
        norm = math.sqrt(sum(x * x for x in en_anc.values()) * sum(x * x for x in vi_anc.values()))
        cost += _ANCHOR_WEIGHT * (1.0 - (dot / norm if norm else 0.0))
    if en_no is not None and vi_no is not None:
        # "Chapter 3" ↔ "Chương 3": the strongest hint there is, both ways.
        cost += -1.0 if en_no == vi_no else 1.0
    return max(cost, 0.0)


def align_chapters(
    en: Sequence[tuple[str, Sequence[str]]],
    vi: Sequence[tuple[str, Sequence[str]]],
    *,
    lang: str = "en",
) -> list[ChapterPair]:
    """Pair chapters in book order, skipping unpaired ones on either side.

    Each chapter is (title, paragraphs). A monotone alignment (like the paragraphs) because
    both books follow the same spine/TOC order; a chapter is paired only when its length is
    plausible for the other and the shared names agree.
    """
    en_len = [sum(_source_len(p, lang) for p in paras) for _, paras in en]
    vi_len = [sum(len(p) for p in paras) for _, paras in vi]
    ratio = _bounded(sum(en_len), sum(vi_len), lang=lang)
    en_anc = [Counter(a for p in paras for a in anchors(p, lang=lang)) for _, paras in en]
    vi_anc = [Counter(a for p in paras for a in anchors(p, lang=lang)) for _, paras in vi]
    en_no = [heading_number(title, is_title=True) for title, _ in en]
    vi_no = [heading_number(title, is_title=True) for title, _ in vi]
    n, m = len(en), len(vi)
    inf = math.inf
    cost = [[inf] * (m + 1) for _ in range(n + 1)]
    back: list[list[tuple[int, int] | None]] = [[None] * (m + 1) for _ in range(n + 1)]
    cost[0][0] = 0.0
    for i in range(n + 1):
        for j in range(m + 1):
            if i == 0 and j == 0:
                continue
            options: list[tuple[float, tuple[int, int]]] = []
            if i and j:
                pair = _chapter_cost(
                    en_len[i - 1],
                    vi_len[j - 1],
                    en_anc[i - 1],
                    vi_anc[j - 1],
                    en_no[i - 1],
                    vi_no[j - 1],
                    ratio,
                )
                options.append((cost[i - 1][j - 1] + pair, (1, 1)))
            if i:
                options.append((cost[i - 1][j] + _CHAPTER_SKIP, (1, 0)))
            if j:
                options.append((cost[i][j - 1] + _CHAPTER_SKIP, (0, 1)))
            best = min(options, key=lambda o: o[0])  # min keeps the first of equal costs
            cost[i][j], back[i][j] = best
    pairs: list[ChapterPair] = []
    i, j = n, m
    while i or j:
        move = back[i][j]
        assert move is not None
        di, dj = move
        pairs.append(ChapterPair(i - 1 if di else None, j - 1 if dj else None))
        i, j = i - di, j - dj
    pairs.reverse()
    return pairs
