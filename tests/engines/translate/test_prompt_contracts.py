"""Prompt assembly contracts for EN/JA translation, redo, self-review and editor refine."""

from __future__ import annotations

import pytest

from yomiflow.content.bible.model import Bible, Character, Edge
from yomiflow.engines.translate import prompt


def _sample_bible() -> Bible:
    return Bible(
        series="S",
        style_notes="Giữ giọng nhẹ nhàng.",
        characters=[
            Character(id="rin", code="rn", name="Rin", narrator_self="tôi", status="confirmed"),
            Character(id="tomo", code="tm", name="Tomo", status="confirmed"),
        ],
        edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")],
    )


def test_chapter_message_formats_narrator_parts_previous_tail_and_scene_breaks() -> None:
    bible = _sample_bible()
    rin = bible.characters[0]

    msg_en = prompt.chapter_message(
        title="## Chapter 1\nThe Start",
        part=2,
        parts=3,
        source_lines=[(1, "Line one."), (2, "Line two.")],
        bible=bible,
        edges=bible.edges,
        narrators=[],
        narrator=rin,
        scene_starts=frozenset({2}),
        previous=[(0, "Prev EN", "Trước VI")],
        lang="en",
    )
    assert msg_en.startswith("# Chapter 1 The Start (phần 2/3)")
    assert "xưng “tôi” trong lời kể" in msg_en
    assert "Lời kể ngôi thứ nhất (“I”)" in msg_en
    assert "EN 0: Prev EN\nVI 0: Trước VI" in msg_en
    assert "[1] Line one.\n— Cảnh mới —\n[2] Line two." in msg_en

    msg_ja = prompt.chapter_message(
        title="第一章",
        part=1,
        parts=1,
        source_lines=[(1, "朝だ。")],
        bible=bible,
        edges=bible.edges,
        narrators=[],
        narrator=rin,
        previous=[(0, "前", "Trước")],
        lang="ja",
    )
    assert "(phần" not in msg_ja
    assert "“俺/僕/私”" in msg_ja
    assert "JA 0: 前\nVI 0: Trước" in msg_ja

    # Without an explicit chapter narrator, generic first-person narrators are listed.
    msg_generic = prompt.chapter_message(
        title="Ch",
        part=1,
        parts=1,
        source_lines=[(1, "Hi.")],
        bible=bible,
        edges=[],
        narrators=["rn (Rin): tôi"],
    )
    assert "## Người kể ngôi thứ nhất\n\n- rn (Rin): tôi" in msg_generic


def test_request_builders_and_language_version_tags() -> None:
    bible = _sample_bible()
    req_scene = prompt.scene_request(2, [3, 4], ["3#1"], pairs="rn→tm: tớ / cậu")
    assert "Cảnh 2." in req_scene and "Ghi chú lời nói cho: 3#1" in req_scene
    assert "Xưng hô trong cảnh này" in req_scene

    pfix = prompt.pronoun_fix_request({3: ["dùng tao"]}, utterances=["3#1"])
    assert pfix.startswith(prompt.PRONOUN_FIX_PREFIX) and "Ghi chú lời nói cho: 3#1" in pfix

    redo_en = prompt.redo_request({2: ["lệch nghĩa"]}, utterances=["2#1"], lang="en")
    redo_ja = prompt.redo_request({2: ["lệch nghĩa"]}, lang="ja")
    assert "tiếng Anh" in redo_en and "Ghi chú lời nói cho: 2#1" in redo_en
    assert "tiếng Nhật" in redo_ja and "Ghi chú lời nói" not in redo_ja

    rev_ja = prompt.self_review_request(
        [1, 2], {2: ["còn chữ Nhật"]}, lang="ja", draft="[1] A\n[2] B", passed=["[0] Trước."]
    )
    assert rev_ja.index("[0] Trước.") < rev_ja.index("[1] A")
    assert "chữ Nhật còn sót" in rev_ja and "- [2]: còn chữ Nhật" in rev_ja

    rep = prompt.repair_request({5: "thiếu <t1>"})
    assert rep.startswith(prompt.REPAIR_PREFIX) and "- [5]: thiếu <t1>" in rep

    ref_sys_ja = prompt.refine_system_prompt(bible, lang="ja")
    assert ref_sys_ja.startswith("TASK: refine") and "Giữ giọng nhẹ nhàng." in ref_sys_ja

    ref_scene = prompt.refine_scene_request(
        title="Ch 1",
        scene_no=2,
        bible=bible,
        edges=bible.edges,
        narrator=bible.characters[0],
        items=[(3, "“おはよう”", "“Chào”", "⟦3#1|rn>tm⟧")],
        qa_hints={3: ["lệch xưng hô"]},
        lang="ja",
    )
    assert "Người kể chương này: rn (Rin), xưng “tôi” trong lời kể." in ref_scene
    assert "JA 3: “おはよう”\n[3] “Chào” ⟦3#1|rn>tm⟧" in ref_scene
    assert "Gợi ý từ Auto QA" in ref_scene and "- [3]: lệch xưng hô" in ref_scene


@pytest.mark.parametrize("version", list(prompt.JA_VERSIONS))
def test_version_for_appends_ja_suffix_only_for_japanese(version: str) -> None:
    assert prompt.version_for(version, "en") == version
    assert prompt.version_for(version, "ja") == f"{version}-{prompt.JA_VERSIONS[version]}"


@pytest.mark.parametrize("lang", ["en", "ja"])
def test_resolve_prompt_never_asks_for_note_codes_in_the_text(lang: str) -> None:
    guide = prompt.resolve_system_prompt(_sample_bible(), lang)
    assert "và ghi chú" not in guide
    assert "KHÔNG chép" in guide and "⟦…⟧" in guide
    assert prompt.RESOLVE_VERSION == "res-v2"
