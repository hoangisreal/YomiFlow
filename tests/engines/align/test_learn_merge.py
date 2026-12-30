"""What a learnt word may change in the notebook: never what the user reviewed (ADR-0017)."""

from __future__ import annotations

from collections import Counter
from typing import Any

import pytest

from yomiflow.content.bible.merge import merge_bibles
from yomiflow.content.bible.model import (
    REFERENCE,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    Status,
)
from yomiflow.engines.align import learn

LINE = learn.PairText(
    1,
    "“Wait, Tomo,” Rin said by the Moon Gate.",
    "“Tớ chờ cậu, Tomo,” Rin nói bên Cổng Trăng.",
)
ADDRESS = {
    "speaker": "Rin",
    "listener": "Tomo",
    "self": "tớ",
    "other": "cậu",
    "pair": 1,
    "evidence": "Tớ chờ cậu, Tomo",
}


def _merge(bible: Bible, volume: int = 1, **reply: Any) -> learn.MergeReport:
    tally = learn.Tally()
    tally.add(learn.LearnReply.model_validate(reply), [LINE])
    return learn.merge_learned(bible, tally, volume=volume)


def _counts(report: learn.MergeReport) -> tuple[int, int, int, int]:
    return report.added, report.updated, report.confirmed, report.proposals


@pytest.mark.parametrize(
    ("target", "status", "after", "counts", "kept"),
    [
        (None, "proposed", "Cổng Trăng", (1, 0, 0, 0), 0),
        ("Cổng Trăng", "confirmed", "Cổng Trăng", (0, 0, 1, 0), 0),
        ("Nguyệt Môn", "proposed", "Cổng Trăng", (0, 1, 0, 0), 0),
        ("Nguyệt Môn", "confirmed", "Nguyệt Môn", (0, 0, 0, 0), 1),
        ("Nguyệt Môn", "pinned", "Nguyệt Môn", (0, 0, 0, 0), 1),
    ],
)
def test_a_learnt_term(
    target: str | None,
    status: Status,
    after: str,
    counts: tuple[int, int, int, int],
    kept: int,
) -> None:
    bible = Bible(series="S")
    if target is not None:
        bible.glossary.append(GlossaryEntry(source="Moon Gate", target=target, status=status))
    report = _merge(
        bible, terms=[{"en": "Moon Gate", "vi": "Cổng Trăng", "evidence": "bên Cổng Trăng"}]
    )
    (entry,) = bible.glossary
    assert entry.target == after and _counts(report) == counts and len(report.kept) == kept
    if target is not None:
        assert entry.status == status


def test_a_name_the_translation_agrees_with_gains_evidence_once() -> None:
    bible = Bible(
        series="S", characters=[Character(id="rin", name="Rin", name_vi="Rin", status="confirmed")]
    )
    names = [{"en": "Rin", "vi": "Rin", "evidence": "Rin nói", "pair": 1}]
    assert _counts(_merge(bible, names=names)) == (0, 0, 1, 0)
    _merge(bible, names=names)
    assert bible.characters[0].evidence == ["Rin nói"]


def test_a_name_is_never_also_a_glossary_term() -> None:
    bible = Bible(series="S", characters=[Character(id="moon", name="Moon Gate")])
    _merge(bible, terms=[{"en": "Moon Gate", "vi": "Cổng Trăng"}])
    assert bible.glossary == []


def _pair(**kw: Any) -> Bible:
    edge = Edge(**{"src": "rin", "dst": "tomo", "self_term": "tôi", "other_term": "cậu", **kw})
    people = [Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")]
    return Bible(series="S", characters=people, edges=[edge])


def test_a_guessed_pair_takes_the_translations_words() -> None:
    bible = _pair(terms_from="llm", doubt="chưa chắc")
    assert _counts(_merge(bible, address=[ADDRESS])) == (0, 1, 0, 0)
    (edge,) = bible.edges
    assert (edge.self_term, edge.other_term, edge.terms_from) == ("tớ", "cậu", REFERENCE)
    assert edge.doubt == "" and edge.evidence == ["Tớ chờ cậu, Tomo"]


@pytest.mark.parametrize("by_user", [{"status": "confirmed"}, {"terms_from": "user"}])
def test_a_pair_the_user_chose_gets_one_proposal_however_often_it_is_learnt(
    by_user: dict[str, str],
) -> None:
    bible = _pair(**by_user)
    before = bible.edges[0].model_copy(deep=True)
    first = _merge(bible, address=[ADDRESS])
    again = _merge(bible, address=[ADDRESS])
    assert bible.edges == [before] and len(bible.proposals) == 1
    assert (first.proposals, again.proposals) == (1, 0)
    assert "Rin → Tomo: bạn chọn tôi/cậu" in first.kept[0]


def test_a_later_volume_starts_a_new_anchor_and_leaves_earlier_volumes_alone() -> None:
    bible = _pair(terms_from="llm")
    assert _counts(_merge(bible, volume=3, address=[ADDRESS])) == (1, 0, 0, 0)

    def words(volume: int) -> tuple[str, str]:
        edge = bible.effective_edge("rin", "tomo", (volume, 1, 1))
        assert edge is not None
        return edge.self_term, edge.other_term

    assert words(2) == ("tôi", "cậu") and words(3) == ("tớ", "cậu")


def test_the_same_words_confirm_the_pair_and_fill_a_missing_call_name() -> None:
    bible = _pair(self_term="tớ", terms_from="llm")
    assert _counts(_merge(bible, address=[{**ADDRESS, "call_name": "Tomo"}])) == (0, 1, 0, 0)
    assert bible.edges[0].call_name == "Tomo" and bible.edges[0].terms_from == REFERENCE
    assert _counts(_merge(bible, address=[ADDRESS])) == (0, 0, 1, 0)


@pytest.mark.parametrize(
    "reply",
    [
        {"names": [{"en": "", "vi": "Rin"}]},
        {"names": [{"en": "Rin", "vi": "Kaede"}]},  # not in the translation
        {"terms": [{"en": "Tomo", "vi": "tomo"}]},  # left as it was: teaches nothing
        {"address": [{**ADDRESS, "self": "bàn"}]},  # not a form of address
        {"address": [{**ADDRESS, "evidence": "Rin nói bên"}]},  # quote without the words
        {"address": [{**ADDRESS, "listener": ""}]},
        # The words are in the quote, but not in the translation.
        {
            "address": [
                {
                    **ADDRESS,
                    "self": "anh",
                    "other": "em",
                    "evidence": "Anh...Rin nói bên Cổng Trăng",
                }
            ]
        },
    ],
)
def test_an_ungrounded_answer_is_dropped(reply: dict[str, Any]) -> None:
    tally = learn.Tally()
    tally.add(learn.LearnReply.model_validate(reply), [LINE])
    assert tally.dropped == 1 and not (tally.names or tally.terms or tally.address)


@pytest.mark.parametrize("evidence", ["Tớ...Rin nói bên Cổng Trăng", "-Tớ chờ cậu…"])
def test_a_short_or_ragged_quote_counts_when_the_translation_has_it(evidence: str) -> None:
    bible = Bible(series="S")
    quote = {**ADDRESS, "evidence": evidence}
    assert _counts(_merge(bible, address=[quote]))[0] > 0
    assert [(e.self_term, e.other_term) for e in bible.edges] == [("tớ", "cậu")]


def test_part_of_a_word_is_no_form_of_address() -> None:
    line = learn.PairText(1, "Go home quickly.", "Đi nhanh về nhà.")
    said = {**ADDRESS, "self": "anh", "other": "em", "evidence": "anh về nhà"}
    tally = learn.Tally()
    tally.add(learn.LearnReply.model_validate({"address": [said]}), [line])
    assert tally.dropped == 1 and not tally.address


def test_a_guess_does_not_replace_what_the_reference_suggested() -> None:
    mine = _pair(self_term="em", other_term="anh", terms_from="user")
    _merge(mine, address=[ADDRESS])
    [learnt] = mine.proposals
    guess = _pair(self_term="mình", other_term="bạn", terms_from="llm")
    again = merge_bibles(mine, guess, volume=1)
    assert again.proposals == [learnt] and again.edges[0].self_term == "em"


def test_a_speaker_is_not_paired_with_themselves() -> None:
    bible = _pair()
    before = len(bible.edges)
    _merge(bible, address=[{**ADDRESS, "listener": "Rin"}])
    assert len(bible.edges) == before and bible.proposals == []


def test_what_the_translation_agrees_with_outlasts_a_later_guess() -> None:
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin", name_vi="Lâm")],
        glossary=[GlossaryEntry(source="Guild", target="Hội")],
    )
    tally = learn.Tally()
    tally.names["rin"] = Counter({"Lâm": 2})
    tally.terms["guild"] = Counter({"Hội": 2})
    assert learn.merge_learned(bible, tally, volume=1).confirmed == 2
    guess = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin", name_vi="Rin")],
        glossary=[GlossaryEntry(source="Guild", target="Bang hội")],
    )
    merged = merge_bibles(bible, guess, volume=1)
    assert (merged.characters[0].name_vi, merged.glossary[0].target) == ("Lâm", "Hội")


def test_a_term_found_by_its_other_name_keeps_the_word_of_the_earlier_volumes() -> None:
    gate = GlossaryEntry(source="月の門", aliases=["Moon Gate"], target="Nguyệt Môn")
    bible = Bible(series="S", glossary=[gate.model_copy(deep=True)])
    report = _merge(bible, terms=[{"en": "Moon Gate", "vi": "Cổng Trăng", "pair": 1}])
    assert bible.glossary == [gate] and len(report.kept) == 1
