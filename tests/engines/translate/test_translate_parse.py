"""Translation parsing, polishing, length thresholds, prompt helpers and glossary rendering."""

from __future__ import annotations

import pytest

from yomiflow.content.bible.model import Bible, GlossaryEntry, render_glossary
from yomiflow.engines.lines import strip_note_codes
from yomiflow.engines.qa.line_checks import term_pattern
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.parse import (
    MERGED,
    SHORT,
    length_problem,
    normalize_quotes,
    parse_output,
    parse_reply_text,
    parse_unresolved,
    polish,
    refine_problem,
)


def test_parse_output_notes_and_continuations() -> None:
    out = parse_output("Here:\n[3] Một ⟦3#1|aq>kz|p=tao/mày⟧\n[3] trùng\n[4] Hai")
    assert out[3].text == "Một"
    assert out[3].notes[0].deviation == "tao/mày"
    assert out[4].text == "Hai"


def test_parse_output_keeps_a_paragraph_broken_before_its_second_utterance() -> None:
    reply = (
        "[5] “Đợi đã,” tôi nói.\n“Cậu định đi đâu?” ⟦5#1|a>b⟧ ⟦5#2|a>b⟧\n"
        "(ghi chú của model)\n[6] Không ai trả lời.\n(Hết cảnh)\n---"
    )
    out = parse_output(reply)
    assert out[5].text == "“Đợi đã,” tôi nói. “Cậu định đi đâu?”"
    assert [n.utterance for n in out[5].notes] == [1, 2]
    assert out[6].text == "Không ai trả lời."  # trailing remarks never reach the book


def test_parse_output_cuts_a_speaker_code_the_model_never_closed() -> None:
    out = parse_output(
        "[3] “Một,” Rin nói. ⟦3#1|aq>kz\n[4] “Hai” ⟦4#1|aq>kz|p=tao/mày “Ba” ⟦4#2|a>b⟧"
    )
    assert out[3].text == "“Một,” Rin nói."
    assert "⟦" not in out[4].text


def test_strip_note_codes_leaves_the_books_own_brackets() -> None:
    assert strip_note_codes("A ⟦2#1|Rn>Tm|p=tao/mày⟧ ⟦2#tn|x: y⟧ B", "A B") == "A B"
    assert strip_note_codes("⟦Trạng thái⟧ ⟦2⟧ ⟦#1⟧", "⟦Status⟧") == "⟦Trạng thái⟧ ⟦2⟧ ⟦#1⟧"
    assert strip_note_codes("Mã ⟦2#1|a>b⟧ đây", "Code ⟦2#1|a&gt;b⟧ here") == "Mã ⟦2#1|a>b⟧ đây"
    # A tag inside a code belongs to the line: without it the line could not be applied at all.
    assert strip_note_codes("Một ⟦2#tn|<t1/>x⟧", "One <t1/>") == "Một<t1/>"


def test_an_unclosed_code_does_not_take_the_text_glued_to_it() -> None:
    assert parse_output("[3] <t1>Một ⟦3#1|aq>kz</t1> hết.")[3].text == "<t1>Một</t1> hết."
    assert parse_output("[3] Một ⟦3#1|aq>kz.Rồi đi.")[3].text == "Một.Rồi đi."


def test_reply_text_and_export_keep_brackets_the_source_line_has() -> None:
    source = "Use ⟦Fireball⟧ now"
    reply = "[3] Dùng ⟦Hỏa cầu⟧ đi. ⟦3#1|aq>kz⟧ ⟦3#tn|bí mật⟧"
    assert parse_reply_text(3, reply, source) == "Dùng ⟦Hỏa cầu⟧ đi."
    assert parse_reply_text(3, "Dùng ⟦Rn⟧ đi.", "Use it now") == "Dùng đi."
    # The book's own translator's note, typed in by hand.
    text = "Sân ⟦TN: chiếu cói⟧ ⟦3#tn|bí mật⟧"
    assert strip_note_codes(text, "Mat ⟦TN: tatami⟧") == "Sân ⟦TN: chiếu cói⟧"


@pytest.mark.parametrize(
    "reply",
    [
        "[12] “Cậu định đi đâu?”\nSửa: cô → cậu theo bảng xưng hô.\n[13] Hết.",  # commentary
        "[12] “Cậu định đi đâu?”\nEN 13: Hello there\n[13] Hết.",  # echoed refine input
        "[12] “Cậu định đi đâu?”\n— Cảnh mới —\n[13] Hết.",  # echoed scene marker
        "[12] “Cậu định đi đâu?”\n“Vâng.”\n[14] Hết.",  # [13] lost its number
    ],
)
def test_parse_output_never_appends_unproven_lines(reply: str) -> None:
    assert parse_output(reply)[12].text == "“Cậu định đi đâu?”"


def test_trailing_commentary_is_not_appended() -> None:
    out = parse_output("[1] Một.\n[2] Hai.\nGhi chú: đã dịch xong cảnh.")
    assert out[2].text == "Hai."
    joined = parse_output("[1] Đầu <t1>giữa\ncuối</t1>.")
    assert joined[1].text == "Đầu <t1>giữa cuối</t1>."


def test_length_problem_thresholds() -> None:
    src = "x" * 100
    assert length_problem(src, "y" * 44) == SHORT
    assert length_problem(src, "y" * 46) is None
    assert length_problem("x" * 79, "y") is None  # too short to judge
    # merged: the excess matches the missing next paragraph
    assert length_problem(src, "y" * 195, missing_next="z" * 100) == MERGED
    assert length_problem(src, "y" * 195) is None
    assert length_problem(src, "y" * 130, missing_next="z" * 100) is None
    # a short exclamation rendered longer is not a merge
    assert length_problem("Oh.", "Ồ, ra vậy.", missing_next="Yes.") is None
    # tags and entities do not count as text
    assert length_problem("<t1>" + src + "</t1>", "&amp;" + "y" * 50) is None
    assert length_problem("<t1/>", "y" * 100, missing_next="z") is None


@pytest.mark.parametrize(
    ("vi", "expected"),
    [
        # Both scorers' top technical error: a drop-cap split glued two words in the book.
        ("<t1>“Anh</t1><t2>tự hào</t2> lắm", "<t1>“Anh</t1> <t2>tự hào</t2> lắm"),
        ("tôi<t1>nói</t1>", "tôi <t1>nói</t1>"),
        ("<t1>T</t1><t2>ôi đi</t2>", "<t1>T</t1><t2>ôi đi</t2>"),  # one-letter drop cap: one word
        ("Tôi <t1>nghĩ</t1> vậy.", "Tôi <t1>nghĩ</t1> vậy."),
        ('"Chào," Rin nói.', "“Chào,” Rin nói."),  # straight quotes from older translations
    ],
)
def test_polish_fixes_glued_words_and_straight_quotes(vi: str, expected: str) -> None:
    assert polish("<t1>“I</t1><t2>’M</t2> “so”", vi) == expected


def test_polish_unglues_colon_and_quote_without_touching_urls_or_times() -> None:
    assert polish("Part 1:The Start", "Phần 1:Khởi đầu") == "Phần 1: Khởi đầu"
    assert polish("hand.“Dark", "tay tôi.“Thiếu nữ") == "tay tôi. “Thiếu nữ"
    assert (
        polish("<t1>hand.</t1>“Dark", "<t1>tay tôi.</t1>“Thiếu nữ") == "<t1>tay tôi.</t1> “Thiếu nữ"
    )
    assert polish("10:30 https://a.b", "10:30 https://a.b") == "10:30 https://a.b"
    assert polish("Read Re:Kindle now", "Đọc Re:Kindle đi") == "Đọc Re:Kindle đi"
    assert polish("mailto:a@b.com", "mailto:a@b.com") == "mailto:a@b.com"
    assert polish("Steins:Gate", "Steins:Gate") == "Steins:Gate"


def test_normalize_quotes_cases() -> None:
    assert normalize_quotes("“Hi.”", '"Chào."') == "“Chào.”"
    assert normalize_quotes("“Hi.”", '"Chào" và "Tạm biệt"') == "“Chào” và “Tạm biệt”"
    assert normalize_quotes("“Hi.”", '"Thiếu ngoặc đóng') == '"Thiếu ngoặc đóng'
    assert normalize_quotes('"ASCII"', '"Giữ nguyên"') == '"Giữ nguyên"'


def test_parse_unresolved_lines_never_reach_the_book() -> None:
    reply = "[2] <t1>Mở thẻ\n? [2] nghi đảo nghĩa “kept away”\n?[5]  không rõ ai nói\n? [x] rác"
    assert parse_unresolved(reply) == {2: "nghi đảo nghĩa “kept away”", 5: "không rõ ai nói"}
    assert parse_output(reply)[2].text == "<t1>Mở thẻ"  # the open tag must not swallow it
    assert 5 not in parse_output(reply)
    # Decorated doubts between the halves of a broken line must not glue them into the book.
    fullwidth = chr(0xFF1F) + " [3] nghi"
    for doubt in ("- ? [3] nghi", "**? [3]** nghi", fullwidth, "* ?[3]: nghi"):
        assert parse_unresolved(doubt) == {3: "nghi"}
        assert parse_output(f"[2] <t1>a\n{doubt}\nb</t1>")[2].text == "<t1>a"


def test_refine_problem_allows_shrinking_a_bloated_draft() -> None:
    src = "He shook his head quietly and turned around to walk away."
    bloated = "Cậu ấy lắc đầu lặng lẽ rồi quay người bước đi. " * 4
    clean = "Cậu ấy lắc đầu lặng lẽ rồi quay người bước đi."
    assert refine_problem(bloated, clean, source_text=src) is None
    assert refine_problem(clean, "Lắc đầu.", source_text=src) is not None


def test_glossary_binds_only_reviewed_terms_and_skips_identity_entries() -> None:
    bible = Bible(series="S")
    bible.glossary = [
        GlossaryEntry(source="Seiran High", target="Cao trung Seiran", status="confirmed"),
        GlossaryEntry(source="family restaurant", target="nhà hàng gia đình"),
        GlossaryEntry(source="Aoyama", target="Aoyama"),
    ]
    out = render_glossary(bible)
    head, hints = out.split("Gợi ý")
    assert "Seiran High" in head and "family restaurant" in hints
    assert "Aoyama" not in out


def test_glossary_patterns_are_whole_word_case_blind_and_built_once() -> None:
    # Built inline for every segment and term, a few thousand imported terms made QA take minutes.
    assert term_pattern("Holy Sword") is term_pattern("Holy Sword")
    assert term_pattern("Holy Sword").search("the holy sword shone")
    assert not term_pattern("Sword").search("a swordfish")


def test_refine_prompts_allow_unresolved_without_the_read_first_pass() -> None:
    system = prompt.refine_system_prompt(Bible(series="S"))
    review = prompt.self_review_request([3], {}, draft="[3] Chào.")
    assert "Lamp → Đèn" in prompt.self_review_request(
        [3], {}, draft="", dynamic_context="Lamp → Đèn"
    )
    for text in (system, review):
        assert "? [n] lý do" in text
        # rev-v3 "read the Vietnamese first, try to disprove" lost the blind A/B (2026-12-10).
        assert "chỉ đọc bản tiếng Việt" not in text
    assert system.startswith("TASK: refine")
    assert prompt.REFINE_PROMPT_VERSION == "ref-v5" and prompt.REVIEW_VERSION == "rev-v5"


def test_refine_prompt_has_no_vi_label() -> None:
    req = prompt.refine_scene_request(
        title="Ch", scene_no=1, bible=Bible(series="S"), edges=[], narrator=None,
        items=[(3, "“Hi.”", "“Chào.”", "")],
    )  # fmt: skip
    assert "VI:" not in req
    assert "EN 3: “Hi.”\n[3] “Chào.”" in req
