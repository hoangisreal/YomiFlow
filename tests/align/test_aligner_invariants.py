"""DP invariants and boundary cases for reference-translation alignment (align/aligner.py)."""

from __future__ import annotations

import math
import random
from collections import Counter

import pytest

from yomiflow.engines.align.aligner import (
    _chapter_cost,
    align_chapters,
    align_paragraphs,
)


def _assert_monotone_partition(
    beads: list[tuple[tuple[int, ...], tuple[int, ...]]], n: int, m: int
) -> None:
    seen_e: list[int] = []
    seen_v: list[int] = []
    for e, v in beads:
        assert e or v, "empty bead is forbidden"
        seen_e.extend(e)
        seen_v.extend(v)
    assert seen_e == list(range(n))
    assert seen_v == list(range(m))


@pytest.mark.parametrize(
    ("en", "vi"),
    [
        ([], []),
        (["One line."], []),
        ([], ["Một dòng."]),
        (
            ["Rin opened the wooden door.", "Tomo looked at the map.", "Night fell over the town."],
            ["Rin mở cánh cửa gỗ.", "Tomo nhìn vào tấm bản đồ.", "Đêm buông xuống thị trấn."],
        ),
        # 2-to-1 merge and 1-to-2 split
        (
            ["Rin smiled.", "Tomo nodded slowly.", "The lantern flickered in the cold wind."],
            [
                "Rin mỉm cười, còn Tomo chậm rãi gật đầu.",
                "Ngọn đèn lồng chập chờn.",
                "Gió lạnh thổi qua.",
            ],
        ),
        # Extreme count mismatch outside DP band -> safe unpaired fallback, never crashes
        ([f"Short line {i}." for i in range(40)], ["Dòng duy nhất."]),
    ],
)
def test_align_paragraphs_satisfies_monotone_partition_and_determinism(
    en: list[str], vi: list[str]
) -> None:
    beads = align_paragraphs(en, vi)
    again = align_paragraphs(en, vi)
    assert beads == again
    _assert_monotone_partition([(b.en, b.vi) for b in beads], len(en), len(vi))
    for b in beads:
        assert 0.0 <= b.score <= 1.0
        if not b.en or not b.vi:
            assert b.score == 0.0


def _long_chapter(n: int) -> tuple[list[str], list[str]]:
    rng = random.Random(1)
    en, vi = [], []
    for _ in range(n):
        size = rng.choice([3, 4, 6, 9, 14, 20, 35])
        cast = ["Rin", "Tomo", "Aki", "Mio", "Sora"]
        names = " ".join(rng.sample(cast, rng.choice([0, 0, 1, 2])))
        en.append(f"so {names} " + "walk " * size)
        vi.append(f"thế {names} " + "bước " * max(1, round(size * rng.uniform(0.9, 1.2))))
    return en, vi


@pytest.mark.parametrize("side", ["en", "vi"])
@pytest.mark.parametrize("start", [0, 200, 450])
def test_a_long_chapter_that_lacks_a_run_of_paragraphs_still_pairs(side: str, start: int) -> None:
    # Off the proportional diagonal by more than the band: half of the pairs were wrong.
    en, vi = _long_chapter(600)
    kept = [i for i in range(600) if not start <= i < start + 150]
    if side == "vi":
        beads = [(b.en, b.vi) for b in align_paragraphs(en, [vi[i] for i in kept])]
        right = sum(1 for k, i in enumerate(kept) if ((i,), (k,)) in set(beads))
    else:
        beads = [(b.en, b.vi) for b in align_paragraphs([en[i] for i in kept], vi)]
        right = sum(1 for k, i in enumerate(kept) if ((k,), (i,)) in set(beads))
    assert right >= 0.98 * len(kept)
    n, m = (600, len(kept)) if side == "vi" else (len(kept), 600)
    _assert_monotone_partition(beads, n, m)


def test_align_paragraphs_rewards_shared_anchors_and_penalizes_merges() -> None:
    en = ["Haruto met Sena near Tower 7.", "They walked silently down the alley."]
    vi_good = ["Haruto gặp Sena gần Tháp 7.", "Họ lặng lẽ đi dọc con hẻm."]
    vi_wrong_anchor = ["Kazuo gặp Yuki gần Tháp 9.", "Họ lặng lẽ đi dọc con hẻm."]
    good = align_paragraphs(en, vi_good)
    wrong = align_paragraphs(en, vi_wrong_anchor)
    assert good[0].score > wrong[0].score

    # 2-to-1 merge gets the 0.9 penalty compared to a matching 1-to-1 length pair.
    merged = align_paragraphs(
        ["First sentence here.", "Second sentence here."],
        ["Câu thứ nhất ở đây và câu thứ hai cũng ở đây luôn."],
    )
    assert len(merged) == 1 and merged[0].en == (0, 1) and merged[0].vi == (0,)
    assert merged[0].score <= 0.9


def test_chapter_cost_and_align_chapters_invariants() -> None:
    # Zero-length chapter or extreme ratio -> infinite cost (never paired).
    assert _chapter_cost(0, 100, Counter(), Counter(), 1, 1, 1.0) == math.inf
    assert _chapter_cost(100, 0, Counter(), Counter(), 1, 1, 1.0) == math.inf
    assert _chapter_cost(10, 10_000, Counter(), Counter(), 1, 1, 1.0) == math.inf

    # Matching chapter numbers beat mismatched chapter numbers, and shared anchors lower cost.
    same_no = _chapter_cost(100, 100, Counter({"rin": 2}), Counter({"rin": 2}), 3, 3, 1.0)
    diff_no = _chapter_cost(100, 100, Counter({"rin": 2}), Counter({"rin": 2}), 3, 4, 1.0)
    no_overlap = _chapter_cost(100, 100, Counter({"rin": 2}), Counter({"kazu": 2}), 3, 3, 1.0)
    assert same_no < diff_no
    assert same_no < no_overlap

    en = [
        ("Prologue", []),  # empty chapter skipped
        ("Chapter 1", ["Rin greeted Tomo at the gate." * 4]),
        ("Chapter 2", ["The silver sword shone in the dark hall." * 4]),
    ]
    vi = [
        ("Chương 1", ["Rin chào Tomo ở cổng thành." * 4]),
        ("Ngoại truyện", ["Một đoạn ngắn cực kỳ khác biệt."]),
        ("Chương 2", ["Thanh kiếm bạc tỏa sáng trong sảnh tối." * 4]),
    ]
    pairs = align_chapters(en, vi)
    en_seen = [p.en for p in pairs if p.en is not None]
    vi_seen = [p.vi for p in pairs if p.vi is not None]
    assert en_seen == [0, 1, 2]
    assert vi_seen == [0, 1, 2]
    assert (1, 0) in {(p.en, p.vi) for p in pairs}
    assert (2, 2) in {(p.en, p.vi) for p in pairs}
