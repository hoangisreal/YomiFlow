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

from yomiflow.formats.txt import heading_number
from yomiflow.source_lang import strip_ruby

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
# Chapters: cost of leaving one unpaired (front matter, translator's notes, a missing chapter).
_CHAPTER_SKIP = 1.5
# Chapters whose lengths differ this much (log of the corrected ratio) are not the same text.
_CHAPTER_MAX_LOG = 1.0
_BAND_MIN = 40  # paragraph DP only looks this far off the diagonal (plus the count difference)
# ...but never further: the band follows the proportional diagonal (i * m / n), so a wide
# count difference needs no wider band, and an uncapped one made the work O(n * m) (a
# translator who splits 600 of 2000 paragraphs took minutes and gigabytes).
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


def ratio_of(en: Sequence[str], vi: Sequence[str], *, lang: str = "en") -> float:
    """Vietnamese characters per source character, kept within sane bounds."""
    return _bounded(sum(_source_len(t, lang) for t in en), sum(len(t) for t in vi), lang=lang)


def _bounded(total_en: int, total_vi: int, *, lang: str = "en") -> float:
    if total_en == 0 or total_vi == 0:
        return 1.0
    # Japanese prose runs ~3.2-5.5 Vietnamese chars per base char (ADR-0018).
    lo, hi = (1.0, 8.0) if lang == "ja" else (0.5, 3.0)
    return min(hi, max(lo, total_vi / total_en))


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
    c = ratio if ratio is not None else ratio_of(en, vi, lang=lang)
    len_en = [_source_len(t, lang) for t in en]
    len_vi = [len(t) for t in vi]
    anc_en = [anchors(t, lang=lang) for t in en]
    anc_vi = [anchors(t, lang=lang) for t in vi]
    band = max(_BAND_MIN, min(abs(n - m) + _BAND_MIN // 2, _BAND_MAX))
    inf = math.inf
    # Only the band is stored (row i covers columns lo[i]..lo[i] + len - 1): memory and time
    # stay O(n * band) whatever the counts, instead of a full (n + 1) x (m + 1) table.
    lo: list[int] = []
    cost: list[list[float]] = []
    back: list[list[tuple[int, int] | None]] = []
    for i in range(n + 1):
        centre = int(i * m / n)
        first, last = max(0, centre - band), min(m, centre + band)
        lo.append(first)
        cost.append([inf] * (last - first + 1))
        back.append([None] * (last - first + 1))

    def at(i: int, j: int) -> float:
        k = j - lo[i]
        return cost[i][k] if 0 <= k < len(cost[i]) else inf

    def step(i: int, j: int, di: int, dj: int) -> float:
        prior = _PRIOR[(di, dj)]
        if di == 0 or dj == 0:
            return prior
        l1 = sum(len_en[i - di : i])
        l2 = sum(len_vi[j - dj : j])
        length, _ = _length_cost(l1, l2, c)
        sim = _similarity(
            frozenset().union(*anc_en[i - di : i]), frozenset().union(*anc_vi[j - dj : j])
        )
        return prior + length + (0.0 if sim is None else _ANCHOR_WEIGHT * (1.0 - sim))

    for i in range(n + 1):
        for k in range(len(cost[i])):
            j = lo[i] + k
            if i == 0 and j == 0:
                cost[0][k] = 0.0
                continue
            best, arg = inf, None
            for di, dj in _PRIOR:
                if di > i or dj > j:
                    continue
                prev = at(i - di, j - dj)
                if prev == inf:
                    continue
                total = prev + step(i, j, di, dj)
                # Ties go to the move listed first (1-1): the same input always gives the
                # same answer.
                if total < best:
                    best, arg = total, (di, dj)
            cost[i][k], back[i][k] = best, arg
    if at(n, m) == inf:  # outside the band: everything unpaired rather than a crash
        return [Bead((i,), (), 0.0) for i in range(n)] + [Bead((), (j,), 0.0) for j in range(m)]
    beads: list[Bead] = []
    i, j = n, m
    while i or j:
        move = back[i][j - lo[i]]
        assert move is not None
        di, dj = move
        e = tuple(range(i - di, i))
        v = tuple(range(j - dj, j))
        beads.append(Bead(e, v, _confidence(e, v, len_en, len_vi, anc_en, anc_vi, c)))
        i, j = i - di, j - dj
    beads.reverse()
    return beads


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
