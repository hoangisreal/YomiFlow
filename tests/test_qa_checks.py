"""Per-segment QA checks: English leftovers and single-quoted speech (OSS audit 2026-12-13)."""

import pytest

from yomiflow.bible.model import Bible
from yomiflow.qa import checks
from yomiflow.qa.checks import english_leftovers, regressions
from yomiflow.store import repo

_BIBLE = Bible(series="S")


def _seg(plain: str) -> repo.SegmentRow:
    return repo.SegmentRow(
        id=1,
        volume_id=1,
        chapter_id=1,
        scene_id=1,
        ordinal=1,
        doc_path="c1.xhtml",
        doc_index=0,
        kind="p",
        source_text=plain,
        plain_text=plain,
        source_hash="h",
    )


def _tr(text: str) -> repo.TranslationRow:
    return repo.TranslationRow(
        segment_id=1,
        text=text,
        origin="llm",
        model="m",
        cache_key=None,
        notes="",
        flag=None,
        human_locked=False,
        locked_at=None,
        updated_at="2026-12-13",
    )


def _codes(en: str, vi: str, speech: int = 0) -> set[str]:
    utts = [repo.UtteranceRow(segment_id=1, idx=i, kind="speech", text="") for i in range(speech)]
    issues = checks._check_segment(_seg(en), _tr(vi), utts, _BIBLE, 1, {}, set())
    return {i.code for i in issues}


@pytest.mark.parametrize(
    "vi",
    [
        # "to" (loud, big), "in" (print), "me" (tamarind), "on" are Vietnamese words too.
        "Cậu ta cười to, nói to đến mức cả lớp nghe thấy.",
        "Mình mang bản in đi in thêm một bản nữa.",
        "Quả me chua, me Tây to lắm.",
        "Tiếng gõ cửa to dần, ông ta in tờ giấy ra rồi đứng lên.",
    ],
)
def test_vietnamese_words_spelled_like_english_are_not_leftovers(vi: str) -> None:
    assert english_leftovers(vi, set()) == []
    assert "english" not in _codes("He laughed loudly and the whole class heard him.", vi)


@pytest.mark.parametrize(
    "vi",
    [
        "Nơi này thơm mùi bánh mì and the house.",
        "Cô ấy bảo: what is this, rồi bỏ đi.",
        # A real English clause still counts its "to"/"in" once English is plainly there.
        "Cậu ấy nói rằng the shop in town mở cửa.",
    ],
)
def test_real_english_leftovers_are_still_flagged(vi: str) -> None:
    assert len(english_leftovers(vi, set())) >= 2
    assert "english" in _codes("The guild hall smelled of bread and the house.", vi)


def test_refine_adding_vietnamese_to_is_not_an_english_regression() -> None:
    en = "He shouted so loudly that the whole class heard him."
    seg, draft = _seg(en), _tr("Cậu ta hét lên khiến cả lớp nghe thấy.")
    better = "Cậu ta hét to, to đến mức cả lớp nghe thấy."
    assert regressions(seg, draft, better, "", [], _BIBLE, 1, {}, set()) == []
    worse = "Cậu ta hét to, the whole class heard him."
    assert regressions(seg, draft, worse, "", [], _BIBLE, 1, {}, set())


def test_single_quoted_speech_counts_as_utterances() -> None:
    # The segmenter treats British ‘…’ as speech; a translation that keeps them has 2 lines too.
    en = "‘Good morning,’ said Rin. ‘Don’t be late.’"
    vi = "‘Chào buổi sáng,’ Rin nói. ‘Đừng đến muộn đấy.’"
    assert "utterances" not in _codes(en, vi, speech=2)
    assert "utterances" in _codes(en, "‘Chào buổi sáng,’ Rin nói.", speech=2)
