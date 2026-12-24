"""Checks that read the source beside the translation: text that went missing, and address terms
judged by the words they translate. Every sentence is invented; the shapes come from real runs."""

from __future__ import annotations

import pytest

from yomiflow.content.bible.model import Bible, Character, Edge, assign_codes
from yomiflow.content.segment.structure import split_utterances
from yomiflow.engines.lines import LOST_NARRATION, LOST_SPEECH, REMARK, lost_text
from yomiflow.engines.qa.line_checks import Issue, check_segment, regressions
from yomiflow.engines.qa.pronouns import forbidden_pronouns
from yomiflow.infra.store import repo


@pytest.mark.parametrize(
    ("source", "vi", "problem"),
    [
        (
            "“And one more.” The captain stopped at the gate and turned. “No singing or whistling. "
            "I cannot say that often enough.”",
            "“Còn nữa.” Thuyền trưởng dừng ở cổng và quay lại.",
            LOST_SPEECH,
        ),
        (
            "“I see,” I said. “Would you show me what this crew does all day?”",
            "“Tôi hiểu rồi,” tôi nói.",
            LOST_SPEECH,
        ),
        ("I took a step closer. “I’ll carry it.”", "“Để tôi mang cho.”", LOST_NARRATION),
        (
            "Honestly, I was glad of any help with that leaking boat. “Fine by me,” I said. “She’s "
            "in good hands, Tomo.”",
            "“Tôi không ý kiến,” tôi nói. “Cô ấy được chăm sóc tốt, Tomo.”",
            LOST_NARRATION,
        ),
        ("“Row!” he yelled.", "(Đoạn này không có trong nguyên văn.)", REMARK),
        # Nothing lost: the speech tag may go, two quotes may be joined, speech may be reported.
        ("“What are you doing?” I asked.", "“Cậu làm gì vậy?”", None),
        (
            "“That was no accident,” I corrected. “Somebody cut the rope.”",
            "“Đó không phải tai nạn, có người đã cắt dây thừng.”",
            None,
        ),
        (
            "“No idea how you found out I’d be at this pier. You could have waited in town.”",
            "Không hiểu cậu đoán ra tôi ở bến này bằng cách nào. Cậu có thể đợi trong phố mà.",
            None,
        ),
        ("I remembered a “Tomo.” He was small.", "Tôi nhớ Tomo. Cậu ấy nhỏ con.", None),
        ("And just like that, I wasn’t cold anymore.", "Thế là hết lạnh.", None),
        ("The river was loud.", "Dòng sông ồn ào.", None),
        ("That word is not in the original.", "Từ đó không có trong nguyên văn.", None),
    ],
)
def test_text_that_went_missing(source: str, vi: str, problem: str | None) -> None:
    assert lost_text(source, vi) == problem


def test_japanese_speech_that_went_missing() -> None:
    source = "「わかった」と彼は言った。「明日の朝、川の向こうの門で待っているから、遅れないで」"
    assert lost_text(source, "“Tôi hiểu rồi,” anh ấy nói.", lang="ja") == LOST_SPEECH
    whole = "“Tôi hiểu rồi,” anh ấy nói. “Sáng mai tôi đợi ở cổng bên kia sông, đừng đến muộn nhé.”"
    assert lost_text(source, whole, lang="ja") is None


@pytest.mark.parametrize(
    ("source", "vi", "expected"),
    [
        # "mình"/"ta" is the speaker only when the source has an I.
        ("“Don’t be too hard on yourself.”", "“Đừng tự làm khó mình quá.”", []),
        ("“It makes you feel ten feet tall.”", "“Nó khiến người đọc thấy mình cao lớn.”", []),
        ("“I think we should row home.”", "“Tớ nghĩ tụi ta nên chèo về, chỗ mình lạnh rồi.”", []),
        ("“I think we should row home.”", "“Mình nghĩ nên chèo về.”", ["mình"]),
        ("“I made that oar.”", "“Mái chèo đó mình làm đấy.”", ["mình"]),
        # "bạn" is a friend.
        ("“Are you two friends?”", "“Hai cậu có phải bạn không?”", []),
        ("“You need a friend.”", "“Bạn cần một người bạn.”", ["bạn"]),
        ("“Where are you going?”", "“Hôm nay bạn đi đâu?”", ["bạn"]),
        # Words quoted inside the speech belong to someone else.
        (
            "“He wrote ‘I miss you every day’ on it.”",
            "“Anh ấy viết ‘ngày nào anh cũng nhớ em’.”",
            [],
        ),
        ("“He wrote it. I saw.”", "“Anh ấy viết đấy. Em thấy mà.”", ["em"]),
        ("“Chocolate?”", "“Sô cô la à?”", []),
    ],
)
def test_the_source_settles_what_an_address_term_means(
    source: str, vi: str, expected: list[str]
) -> None:
    assert forbidden_pronouns(vi, "tớ", "cậu", source) == expected


def _bible() -> Bible:
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")],
        edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")],
    )
    assign_codes(bible)
    return bible


def _rows(
    source: str, vi: str, notes: str
) -> tuple[repo.SegmentRow, repo.TranslationRow, list[repo.UtteranceRow]]:
    seg = repo.SegmentRow(
        id=1,
        volume_id=1,
        chapter_id=1,
        scene_id=1,
        ordinal=7,
        doc_path="a.xhtml",
        doc_index=0,
        kind="p",
        source_text=source,
        plain_text=source,
        source_hash="h",
    )
    line = repo.TranslationRow(
        segment_id=1,
        text=vi,
        origin="llm",
        model="m",
        cache_key=None,
        notes=notes,
        flag=None,
        human_locked=False,
        locked_at=None,
        updated_at="",
    )
    said = [
        repo.UtteranceRow(segment_id=1, idx=u.index, kind=u.kind, text=u.text)
        for u in split_utterances(source)
    ]
    return seg, line, said


def _check(source: str, vi: str, notes: str) -> list[Issue]:
    bible = _bible()
    rin, tomo = (c.code for c in bible.characters)
    seg, line, said = _rows(source, vi, notes.replace("A>B", f"{rin}>{tomo}"))
    return check_segment(seg, line, said, bible, 1, {1: 1}, set())


@pytest.mark.parametrize(
    ("vi", "mark", "codes"),
    [
        # Weak models add "on purpose" to every line: worth a finding only when it is used.
        ("“Tớ mượn thuyền nhé.”", "tớ/cậu", []),
        ("“Tao mượn thuyền nhé.”", "tao/mày", ["deviation"]),
        ("“Tao mượn thuyền nhé.”", "tao/mày, gọi Tomo", ["deviation"]),
        # The mark says one thing and the line another: a slip, not a choice.
        ("“Tôi mượn thuyền nhé.”", "tớ/cậu", ["pronoun"]),
        ("“Tôi mượn thuyền nhé.”", "tao/mày", ["pronoun"]),
    ],
)
def test_a_deliberate_change_is_one_the_line_makes(vi: str, mark: str, codes: list[str]) -> None:
    issues = _check("“I’m borrowing the boat.”", vi, f"⟦7#1|A>B|p={mark}⟧")
    assert [i.code for i in issues] == codes


def test_speech_without_a_note_is_checked_by_the_speaker_of_its_line() -> None:
    source = "“Listen,” she said. “I never touched the rope.”"
    vi = "“Nghe này,” cô ấy nói. “Tôi chưa hề đụng vào dây thừng.”"
    assert [i.code for i in _check(source, vi, "⟦7#1|A>B⟧")] == ["pronoun"]
    assert _check(source, vi.replace("Tôi", "Tớ"), "⟦7#1|A>B⟧") == []
    assert _check(source, vi, "") == []  # nobody knows who speaks


def test_an_edit_that_drops_a_sentence_is_refused() -> None:
    source = "“I see,” I said. “Would you show me what this crew does all day?”"
    seg, line, said = _rows(
        source, "“Tôi hiểu,” tôi nói. “Cho tôi xem cả ngày thủy thủ đoàn làm gì nhé?”", ""
    )
    bible = _bible()
    worse = regressions(seg, line, "“Tôi hiểu,” tôi nói.", "", said, bible, 1, {1: 1}, set())
    assert any("thiếu một lời thoại" in w for w in worse)
