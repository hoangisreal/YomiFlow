"""Synthetic English book + "Vietnamese translation" pairs for the alignment tests.

Every word is generated here from invented syllables: no real book or translation is used.
The Vietnamese side keeps the invented names and is ~1.25x as long, with noise, like a real
translation; dialogue lines carry address words so the learn step has something to find.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

from support.epub_builder import Chapter, build_epub

NAMES = ("Rin", "Tomo", "Kaede")
_EN_SYLLABLES = ("ka", "lo", "mi", "ter", "san", "dor", "vel", "pra", "ny", "ost", "un", "re")
_VI_SYLLABLES = ("bạn", "cũng", "đường", "nhà", "trời", "ngày", "mưa", "sáng", "lặng", "phố")
ADDRESS = {("Rin", "Tomo"): ("tớ", "cậu"), ("Tomo", "Rin"): ("tôi", "cô")}


@dataclass
class Para:
    en: str
    vi: str


def _words(rng: random.Random, pool: tuple[str, ...], n: int) -> list[str]:
    return ["".join(rng.choice(pool) for _ in range(rng.randint(1, 2))) for _ in range(n)]


def _paragraph(rng: random.Random) -> Para:
    n = rng.choice((4, 8, 15, 30, 60))
    en_words = _words(rng, _EN_SYLLABLES, n)
    name = rng.choice(NAMES)
    en_words.insert(rng.randint(1, len(en_words)), name)
    en = " ".join(en_words).capitalize() + "."
    if rng.random() < 0.4:
        speaker, listener = rng.choice(list(ADDRESS))
        self_t, other_t = ADDRESS[(speaker, listener)]
        en = f"“{en[:-1]}, {listener},” {speaker} said."
        head = f"“{self_t.capitalize()} nghĩ"
        tail = f"{other_t} à, {listener},” {speaker} nói."
        target = int(len(en) * 1.25 * rng.uniform(0.85, 1.15)) - len(head) - len(tail)
        words: list[str] = [rng.choice(_VI_SYLLABLES)]
        while sum(len(w) + 1 for w in words) < target:
            words.append(rng.choice(_VI_SYLLABLES))
        vi = f"{head} {' '.join(words)} {tail}"
    else:
        target = int(len(en) * 1.25 * rng.uniform(0.85, 1.15))
        words = []
        while sum(len(w) + 1 for w in words) < target:
            words.append(rng.choice(_VI_SYLLABLES))
        words.insert(rng.randint(1, len(words)), name)
        vi = " ".join(words).capitalize() + "."
    return Para(en, vi)


def make_chapters(seed: int, chapters: int = 3, paras: int = 24) -> list[list[Para]]:
    rng = random.Random(seed)
    return [[_paragraph(rng) for _ in range(paras)] for _ in range(chapters)]


def _body(title: str, paragraphs: list[str]) -> str:
    return f"<h1>{title}</h1>\n" + "\n".join(f"<p>{p}</p>" for p in paragraphs)


def write_en(path: Path, book: list[list[Para]]) -> Path:
    return build_epub(
        path,
        [
            Chapter(f"ch{k:02}.xhtml", f"Chapter {k}", _body(f"Chapter {k}", [p.en for p in ch]))
            for k, ch in enumerate(book, start=1)
        ],
        title="Invented Tale",
    )


def write_vi(
    path: Path,
    book: list[list[Para]],
    *,
    front_page: bool = False,
    drop: int | None = None,
    merge_first: bool = False,
) -> Path:
    """The "translation": optionally with a translator's page first, a chapter left out, or
    the first two paragraphs of each chapter merged into one (as translators do)."""
    chapters: list[Chapter] = []
    if front_page:
        chapters.append(
            Chapter(
                "credits.xhtml",
                "Lời người dịch",
                _body("Lời người dịch", ["Bản dịch này làm vì yêu thích, đọc vui nhé."]),
                lang="vi",
            )
        )
    for k, ch in enumerate(book, start=1):
        if drop == k:
            continue
        vi = [p.vi for p in ch]
        if merge_first and len(vi) > 2:
            vi = [vi[0] + " " + vi[1], *vi[2:]]
        chapters.append(
            Chapter(f"c{k:02}.xhtml", f"Chương {k}", _body(f"Chương {k}", vi), lang="vi")
        )
    return build_epub(path, chapters, title="Truyện bịa")
