"""Per-segment and volume-level QA checks: English leftovers, quotes, echo, drift and pronouns."""

import re
import unicodedata
from pathlib import Path

import pytest
from support.pipeline import run_mock_prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    assign_codes,
)
from yomiflow.content.bible.usage import usage
from yomiflow.content.segment.structure import split_utterances
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.qa.leftovers import english_leftovers
from yomiflow.engines.qa.line_checks import check_segment, regressions
from yomiflow.engines.qa.pronouns import forbidden_pronouns
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.store import repo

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
    issues = check_segment(_seg(en), _tr(vi), utts, _BIBLE, 1, {}, set())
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


@pytest.mark.parametrize(
    ("text", "speech"),
    [
        # Typeset with an opening quote, but an apostrophe: no speech (trial 2026-12-22).
        ("‘Cause… dear sis, you just don’t understand. I was. This. CLOSE.", 0),
        ("I felt my face warming ‘cause of the dream, so I dropped the topic.", 0),
        ("Go get ‘em, she thought. It was ‘bout time.", 0),
        ("They sold old rock ‘n’ roll records.", 0),
        # The same words inside a closed pair are British speech.
        ("‘Cause of death?’ asked the inspector.", 1),
        ("Go get ‘em, she thought. ‘Fine,’ he said.", 1),
        ("‘I don’t know,’ she said. ‘Ask him.’", 2),
    ],
)
def test_an_elision_is_not_an_opening_quote(text: str, speech: int) -> None:
    assert len(split_utterances(text)) == speech


@pytest.mark.parametrize(
    ("en", "vi", "flagged"),
    [
        ("“Ha ha ha ha!” he laughed.", "“Ha ha ha ha!” cậu ta cười.", False),
        ("“Bwahahaha!”", "“Há há há há há!”", False),
        ("Oh god. Oh no no no no.", "Ôi trời ơi. Ôi không không không không.", False),
        ("“No, no, no, no!”", "“Không không không không!”", False),
        # A model stuck in a loop: nothing repeats in the source.
        ("Night fell over the river.", "Đêm đêm đêm đêm buông xuống dòng sông.", True),
        ("“No,” she said.", "“Không không không không,” cô nói.", True),
    ],
)
def test_repeated_words_are_flagged_only_when_the_source_does_not_repeat(
    en: str, vi: str, flagged: bool
) -> None:
    assert ("repeat" in _codes(en, vi)) is flagged


def test_qa_catches_planted_errors(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_mock_prescan(db, vol, mock)
    segs = {s.plain_text: s for s in repo.list_segments(conn, volume_id=vol)}
    rin = segs["“Good morning,” said Rin. “Did you sleep well?”"]
    tomo = segs["“Not at all,” Tomo answered."]
    hall = segs["The guild hall smelled of bread."]
    river = segs["Night fell over the river."]

    def put(seg: repo.SegmentRow, text: str, notes: str = "") -> None:
        repo.write_machine_translation(
            conn, segment_id=seg.id, text=text, origin="llm", model="m", cache_key=None, notes=notes
        )

    bible = load_bible(conn, 1)
    bible.glossary[0].status = "pinned"
    save_bible(conn, 1, bible)
    code = {c.id: c.code for c in bible.characters}
    rn, tm = code["rin"], code["tomo"]
    # Rin→Tomo is tớ/cậu: "tao" is forbidden; pro-drop and third person are fine.
    put(
        rin,
        "“Chào buổi sáng,” Rin nói. “Tao hỏi mày ngủ ngon không?”",
        f"⟦{rin.ordinal}#1|{rn}>{tm}⟧ ⟦{rin.ordinal}#2|{rn}>{tm}⟧",
    )
    put(tomo, "“Chẳng ngon chút nào,” Tomo đáp.", f"⟦{tomo.ordinal}#1|{tm}>{rn}⟧")
    # Mostly translated with English left in: "english", not "echo" (that is a whole-line echo).
    put(hall, "Nơi này thơm mùi bánh mì and the house.")
    put(river, "Đêm đêm đêm đêm buông xuống dòng sông.")
    issues = run_qa(conn, vol)
    by_seg: dict[int, set[str]] = {}
    for i in issues:
        by_seg.setdefault(i.segment_id or 0, set()).add(i.code)
    assert "pronoun" in by_seg[rin.id]
    assert "pronoun" not in by_seg.get(tomo.id, set())
    assert {"english", "glossary"} <= by_seg[hall.id]
    assert "repeat" in by_seg[river.id]
    assert any(i.code == "untranslated" for i in issues)
    assert repo.list_qa_issues(conn, volume_id=vol)
    # "Bỏ qua" survives a QA rerun, full or per segment, until the translation changes
    repeat = next(i for i in repo.list_qa_issues(conn, volume_id=vol) if i.code == "repeat")
    repo.resolve_qa_issue(conn, repeat.id)
    run_qa(conn, vol)
    run_qa(conn, vol, segment_ids=[river.id])
    assert all(i.code != "repeat" for i in repo.list_qa_issues(conn, volume_id=vol))
    repo.clear_machine_translations(conn, segment_ids=[river.id])
    put(river, "Đêm đêm đêm đêm buông xuống dòng sông lạnh.")
    run_qa(conn, vol)
    assert any(i.code == "repeat" for i in repo.list_qa_issues(conn, volume_id=vol))


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        ("“Cậu ấy đi rồi, chúng ta về thôi.”", []),
        ("“Tao bảo rồi mà.”", ["tao"]),
        ("“Cô ta là bạn bè của tôi.”", []),
        ("“Đi thôi.”", []),
        # Seen in the first real run (benchmark book, vol. 1): not second-person address.
        ("“Chuyện này phải giữ kín giữa hai ta đấy!”", []),
        ("“Bọn mình vẫn là bạn mà, cậu biết đấy?”", []),
        ("“Tôi chỉ biết cậu ta qua mấy lần làm việc nhóm.”", []),
        ("“Tôi muốn làm bạn với cậu.”", []),
        ("“Tớ tới ngay.”", ["tớ"]),  # a real deviation is still caught
        ("“Bạn đi đâu đấy?”", ["bạn"]),
        ("“Tôi đi với bạn.”", ["bạn"]),  # "với bạn" is still address
        # Leaked romantic/kinship anh/em in peer dialogue are caught, while 3rd-person,
        # kinship nouns, compounds and proper-name titles stay quiet.
        ("“Để anh đưa em về nhé.”", ["anh", "em"]),
        ("“Em không sao đâu, anh đừng lo.”", ["em", "anh"]),
        ("“Sách của anh đâu rồi?”", ["anh"]),
        ("“Anh ơi, đợi đã!”", ["anh"]),
        ("“Anh, cậu đi đâu đấy?”", ["anh"]),  # comma splits vocative from "cậu"
        ("“Em cậu đi đâu đấy?”", []),  # no comma: possessive "your younger sibling"
        ("“Anh ấy là anh trai của tôi.”", []),
        ("“Em gái cậu học cùng đàn anh Tanaka à?”", []),
        ("“Hai anh em nhà đó đúng là anh hùng.”", []),
        ("“Cậu giỏi tiếng Anh thật đấy.”", []),
        ("“Trẻ em ở đây thích đọc truyện lắm.”", []),
        ("“Chị Yuki bảo làm anh khó lắm.”", []),
        # Expanded noun/colloquial "bạn" guards (seen on the benchmark chapter).
        ("“Cậu còn khối bạn khác để chơi mà.”", []),
        ("“Đây là lý do cậu không có bạn.”", []),
        ("“Khoe khéo ghê, ông bạn.”", []),
        # Peer slips the QA used to miss, and the words that only look like pronouns.
        ("“Cô định đi đâu?”", ["cô"]),
        ("“Mình đi trước nhé.”", ["mình"]),
        ("“Tui không biết.”", ["tui"]),
        ("“Ông đừng có đùa.”", ["ông"]),
        ("“Tôi cô đơn lắm.”", []),
        ("“Cô giáo gọi cậu kìa.”", []),
        ("“Lo việc của mình đi.”", []),
        ("“Tự mình làm đi.”", []),
        ("“Ông bà tôi ở quê.”", []),
        ("“Cô Aoyama đâu rồi?”", []),
        ("“Tụi mình đi thôi.”", []),
        ("“Thầy cô sẽ mắng đấy.”", []),
        ("“Cô y tá bảo thế.”", []),
        ("“Bà con hàng xóm biết hết.”", []),
        ("“Cậu nghĩ mình là ai?”", []),
        ("“Hai đứa mình thôi.”", []),
        ("“Trong lòng mình thấy lạ lắm.”", []),
        ("“Phải biết giữ mình chứ.”", []),
        ("“Lo cho mình trước đi.”", []),
        ("“Nhà mình ở gần đây.”", []),
        # Real run: after the speaker's own "tôi", a later "mình" is reflexive ("myself").
        ("“Tôi biết mình nấu ăn không giỏi nhất.”", []),
        ("“Mình biết tôi nấu ăn dở.”", ["mình"]),
        # Kinship word + a job or an age word: someone else, not the listener.
        ("“Ông bác sĩ bảo thế.”", []),
        ("“Bà lão đó là ai?”", []),
        ("“Ông lão bán cá về rồi.”", []),
        ("“Cô nhân viên vừa gọi.”", []),
        ("“Ông giám đốc đang bận.”", []),
        ("“Ông bác bỏ chuyện đó à?”", ["ông"]),  # "bác" alone is a verb here
        ("“Cô nhân tiện mua giúp nhé.”", ["cô"]),
    ],
)
def test_negative_pronoun_rule(utterance: str, expected: list[str]) -> None:
    assert forbidden_pronouns(utterance, "tôi", "cậu") == expected


def test_negative_pronoun_rule_for_kinship_edge() -> None:
    assert forbidden_pronouns("“Em chào anh ạ.”", "em", "anh") == []
    assert forbidden_pronouns("“Chị ơi, em làm xong rồi.”", "em", "anh") == ["chị"]
    assert forbidden_pronouns("“Cậu đi đâu thế?”", "em", "anh") == ["cậu"]


def test_unbalanced_quote_qa(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    # Find a segment with curly quotes in source; give it an unbalanced curly quote in VI.
    quoted = next(s for s in segs if "“" in s.plain_text and "”" in s.plain_text)
    repo.write_machine_translation(
        conn, segment_id=quoted.id, text="“Thiếu ngoặc đóng", origin="llm", model="m", cache_key=""
    )
    issues = run_qa(conn, vol, segment_ids=[quoted.id])
    assert any(i.code == "quotes" for i in issues)


def test_echoed_source_is_an_echo_error_not_an_english_warning(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    segs = [s for s in repo.list_segments(conn, volume_id=vol) if len(s.plain_text) >= 20]
    echoed, partial, locked = segs[0], segs[1], segs[2]
    # The model returned the English line unchanged: an untranslated line, not "a few leftovers".
    repo.write_machine_translation(
        conn, segment_id=echoed.id, text=echoed.source_text, origin="llm", model="m", cache_key=""
    )
    repo.write_machine_translation(
        conn,
        segment_id=partial.id,
        text="Buổi sáng ở thị trấn nhỏ yên ắng, the town was of quiet.",
        origin="llm",
        model="m",
        cache_key="",
    )
    repo.set_human_translation(conn, segment_id=locked.id, text=locked.plain_text)
    by_seg: dict[int, set[str]] = {}
    for i in run_qa(conn, vol, segment_ids=[echoed.id, partial.id, locked.id]):
        if i.segment_id is not None:
            by_seg.setdefault(i.segment_id, set()).add(i.code)
    assert "echo" in by_seg[echoed.id] and "english" not in by_seg[echoed.id]
    assert "echo" not in by_seg.get(partial.id, set())
    assert "echo" not in by_seg.get(locked.id, set())  # the user's own wording is not judged


def test_qa_flags_glossary_drift_bible_suspect_and_friend_nouns(tmp_path: Path) -> None:
    assert forbidden_pronouns("“Đây là bạn của anh, một bạn mới.”", "em", "anh") == []
    assert forbidden_pronouns("“Tình bạn này quý lắm.”", "tôi", "cậu") == []
    assert forbidden_pronouns("“Bạn mới đi đâu về?”", "tôi", "cậu") == ["bạn"]
    assert forbidden_pronouns("“Bạn tốt nhất đừng nói.”", "tôi", "cậu") == ["bạn"]

    _db, conn, vol = fixture_volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")],
        edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")],
        glossary=[GlossaryEntry(source="the", target="từ khóa chốt", status="confirmed")],
    )
    assign_codes(bible)
    save_bible(conn, 1, bible)
    # Give every speech segment a pronoun slip so rin→tomo accumulates >= 4 warnings,
    # and omit the confirmed glossary target on translated segments so glossary_drift fires.
    for s in segs:
        utts = repo.list_utterances(conn, [s.id])
        speech = [u for u in utts if u.kind == "speech"]
        if speech:
            text = " ".join("“Tao nói rồi.”" for _ in speech)
            notes = " ".join(
                f"⟦{s.ordinal}#{u.idx}|{bible.characters[0].code}>{bible.characters[1].code}⟧"
                for u in speech
            )
        else:
            text, notes = "Đoạn tường thuật bình thường.", ""
        repo.write_machine_translation(
            conn, segment_id=s.id, text=text, origin="llm", model="m", cache_key=None, notes=notes
        )
    issues = run_qa(conn, vol)
    assert any(i.segment_id is None and i.code == "glossary_drift" for i in issues)
    assert any(i.segment_id is None and i.code == "bible_suspect" for i in issues)
    # Dismissing a volume-level audit suppresses it on the next QA run while unchanged.
    vol_rows = [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]
    assert vol_rows
    for row in vol_rows:
        repo.resolve_qa_issue(conn, row.id)
    run_qa(conn, vol)
    assert not [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]
    # Nor does it come back because a line was edited and the counts in it moved...
    line = next(s for s in segs if re.search(r"\bthe\b", s.plain_text, re.IGNORECASE))
    repo.write_machine_translation(
        conn,
        segment_id=line.id,
        text="Từ khóa chốt ở đây rồi.",
        origin="llm",
        model="m",
        cache_key=None,
        notes="",
    )
    now = {(i.code, i.message) for i in run_qa(conn, vol) if i.segment_id is None}
    assert now - {(r.code, r.message) for r in vol_rows}
    assert not [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]
    # ...while the same finding about another term is another finding.
    bible.glossary = [GlossaryEntry(source="the", target="từ khác", status="confirmed")]
    save_bible(conn, 1, bible)
    run_qa(conn, vol)
    left = [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]
    assert [r.code for r in left] == ["glossary_drift"]


@pytest.mark.parametrize(
    ("target", "line", "found"),
    [
        ("Cổng Thuỷ", "Cổng Thủy mở ra.", True),
        ("Cổng Thủy", "cổng thuỷ mở ra.", True),
        ("Hoả Hoàn", unicodedata.normalize("NFD", "Hỏa Hoàn cháy."), True),
        ("Khoẻ", "Khỏe rồi.", True),
        ("Cổng Thuỷ", "Cổng Thúy mở ra.", False),  # another tone is another word
        ("Cổng Thuỷ", "Cổng Thuy mở ra.", False),
        ("Ủy", "Con quỷ đã đi.", False),  # the u of "qu" bears no tone
    ],
)
def test_a_term_is_found_in_either_spelling(target: str, line: str, found: bool) -> None:
    bible = Bible(
        series="S", glossary=[GlossaryEntry(source="Gate", target=target, status="confirmed")]
    )
    seg, tr = _seg("The Gate opened."), _tr(line)
    codes = {i.code for i in check_segment(seg, tr, [], bible, 1, {1: 1}, set())}
    assert ("glossary" not in codes) is found
    (row,) = usage(bible, [seg], {seg.id: tr})
    assert row.missing == (0 if found else 1)


def test_a_dismissed_switch_hides_no_switch_in_another_chapter(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    at = "a→b: đổi xưng hô từ “tôi” sang “anh” ở chương {} đoạn 3 mà sổ tay chưa ghi"
    first, other, tenth = (at.format(n) for n in (1, 2, 12))
    repo.replace_qa_issues(conn, volume_id=vol, issues=[(None, "warning", "pronoun_flip", first)])
    (row,) = repo.list_qa_issues(conn, volume_id=vol)
    repo.resolve_qa_issue(conn, row.id)
    found = [(None, "warning", "pronoun_flip", m) for m in (first, other, tenth)]
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)
    assert [r.message for r in repo.list_qa_issues(conn, volume_id=vol)] == [other, tenth]


def test_an_edge_is_the_last_one_in_force() -> None:
    def edge(word: str, *anchor: int) -> Edge:
        at = Anchor(volume=anchor[0], chapter=anchor[1], segment=anchor[2]) if anchor else None
        return Edge(src="a", dst="b", self_term=word, other_term="cậu", anchor=at)

    other = Edge(src="b", dst="a", self_term="em", other_term="anh")
    bible = Bible(series="S", edges=[edge("ta", 2, 1, 1), other, edge("tôi"), edge("tớ", 1, 3, 1)])
    in_force = {
        at: e.self_term if (e := bible.effective_edge("a", "b", at)) else None
        for at in [(1, 1, 1), (1, 3, 1), (1, 9, 9), (2, 1, 1)]
    }
    assert list(in_force.values()) == ["tôi", "tớ", "tớ", "ta"]
    bible.edges.append(edge("mình", 2, 1, 1))  # of two from one place, the later entry
    last = bible.effective_edge("a", "b", (3, 1, 1))
    assert last is not None and last.self_term == "mình"
    assert bible.effective_edge("a", "c", (3, 1, 1)) is None
