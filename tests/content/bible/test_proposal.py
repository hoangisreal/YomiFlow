"""What a proposal shows is what taking it does: before and after, entry by entry."""

from __future__ import annotations

from typing import Any

import pytest

from yomiflow.content.bible.changes import (
    NotebookChange,
    PairChange,
    PersonChange,
    StyleChange,
    TermChange,
    apply_changes,
)
from yomiflow.content.bible.model import Bible, Character, Edge, GlossaryEntry
from yomiflow.content.bible.proposal import proposed_entries
from yomiflow.content.bible.share import SharedEntry
from yomiflow.content.bible.xungho import load_rules


def _notebook() -> Bible:
    return Bible(
        series="S",
        style_notes="Câu ngắn.",
        characters=[
            Character(id="ada", name="Ada", name_vi="A Đa", aliases=["Addie"], notes="hay quên"),
            Character(id="tom", name="Tom", gender="male"),
        ],
        edges=[
            Edge(src="ada", dst="tom", self_term="tớ", other_term="cậu", source_volume=1),
            Edge(src="tom", dst="ada", self_term="tôi", other_term="cô", source_volume=1),
        ],
        glossary=[GlossaryEntry(source="Moon Gate", target="Cổng Trăng", note="ở phía bắc")],
    )


def _seen(*changes: NotebookChange, volume: int = 1) -> list[SharedEntry]:
    return proposed_entries(_notebook(), changes, volume=volume, rules=load_rules())


def _take(entries: list[SharedEntry], volume: int = 1) -> Bible:
    changes = [c for e in entries for c in e.changes]
    return apply_changes(_notebook(), changes, volume=volume, rules=load_rules())


def _fields(entry: SharedEntry) -> list[tuple[str, str, str]]:
    return [(f.name, f.mine, f.theirs) for f in entry.fields]


def test_each_entry_shows_before_and_after_and_nothing_is_left_once_taken() -> None:
    changes: list[NotebookChange] = [
        TermChange(op="edit", key="moon gate", source="Lunar Gate", note=""),
        PairChange(op="add", src="Mira", dst="tom", self_term="em", other_term="anh"),
        PersonChange(op="add", name="Mira", gender="female"),
        PersonChange(op="edit", key="tom", name_vi="Tôm"),
        StyleChange(text="Câu dài."),
    ]
    entries = _seen(*changes)
    # New people come before the pair that needs them, wherever the model put them.
    assert [(e.kind, e.label, e.state) for e in entries] == [
        ("person", "Mira", "new"),
        ("person", "Tom", "differs"),
        ("pair", "Mira → Tom", "new"),
        ("term", "Moon Gate", "differs"),
        ("style", "", "differs"),
    ]
    assert entries[2].needs == [entries[0].key]
    assert _fields(entries[1]) == [("name_vi", "", "Tôm")]
    assert _fields(entries[2]) == [("self_term", "", "em"), ("other_term", "", "anh")]
    assert _fields(entries[3]) == [
        ("source", "Moon Gate", "Lunar Gate"),
        ("note", "ở phía bắc", ""),
    ]
    now = _take(entries)
    assert [c.name for c in now.characters] == ["Ada", "Tom", "Mira"]
    (pair,) = [e for e in now.edges if e.self_term == "em"]
    assert now.by_id(pair.src) == now.characters[2] and pair.dst == "tom"
    # Compared again, what was taken is not offered again: not even what has another name now.
    assert proposed_entries(now, changes, volume=1, rules=load_rules()) == []


def test_a_new_word_of_address_counts_from_the_open_volume_and_says_so() -> None:
    (entry,) = _seen(
        PairChange(op="edit", key="ada>tom@0.0.0", self_term="em", other_term="anh"), volume=3
    )
    assert [(f.mine, f.theirs, f.start and f.start.volume) for f in entry.fields] == [
        ("tớ", "em", 3),
        ("cậu", "anh", 3),
    ]
    now = _take([entry], volume=3)
    words = [now.effective_edge("ada", "tom", (v, 1, 1)) for v in (2, 3)]
    assert [e and e.self_term for e in words] == ["tớ", "em"]


def test_adding_what_is_there_is_an_edit_that_takes_no_name_away() -> None:
    person, pair, term = _seen(
        PersonChange(op="add", name="Addie", aliases=["Ace"], name_vi="A Đa"),
        PairChange(op="add", src="Ada", dst="Tom", self_term="tớ", other_term="ông"),
        TermChange(op="add", source="moon gate", target="Nguyệt Môn"),
    )
    assert _fields(person) == [("aliases", "Addie", "Addie, Ace")]
    assert _fields(pair) == [("other_term", "cậu", "ông")]
    assert _fields(term) == [("target", "Cổng Trăng", "Nguyệt Môn")]
    now = _take([person, pair, term])
    assert (len(now.characters), len(now.edges), len(now.glossary)) == (2, 2, 1)
    assert now.characters[0].name == "Ada"


def test_a_person_who_goes_says_how_many_pairs_go_along() -> None:
    entries = _seen(
        PairChange(op="edit", key="ada>tom@0.0.0", self_term="em"),
        PersonChange(op="delete", key="Ada"),
        PairChange(op="delete", key="tom>ada@0.0.0"),
        TermChange(op="delete", key="Moon Gate"),
        PersonChange(op="delete", key="Nobody"),  # is not there: nothing to do
    )
    assert [(e.label, e.state) for e in entries] == [("Ada", "deleted"), ("Moon Gate", "deleted")]
    assert ("pairs", "2", "") in _fields(entries[0]) and ("name", "Ada", "") in _fields(entries[0])
    now = _take(entries)
    assert ([c.id for c in now.characters], now.edges, now.glossary) == (["tom"], [], [])


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"kind": "person", "op": "edit", "key": "Bob", "name_vi": "B"}, "proposal_entry_missing"),
        (
            {"kind": "pair", "op": "add", "src": "Bob", "dst": "tom", "self_term": "tớ"},
            "proposal_entry_missing",
        ),
        ({"kind": "pair", "op": "edit", "key": "x>y@0.0.0"}, "proposal_entry_missing"),
        ({"kind": "term", "op": "edit", "key": "Sun", "target": "B"}, "proposal_entry_missing"),
        (
            {"kind": "pair", "op": "edit", "key": "ada>tom@0.0.0", "self_term": "Tomu"},
            "address_words_invalid",
        ),
        ({"kind": "term", "op": "add", "source": "Sun"}, "change_target_missing"),
        ({"kind": "person", "op": "edit", "key": "tom", "aliases": ["Ada"]}, "change_name_taken"),
    ],
)
def test_one_mistake_is_named_and_the_rest_can_be_taken(change: dict[str, Any], code: str) -> None:
    kinds: dict[str, type[PersonChange | PairChange | TermChange]] = {
        "person": PersonChange,
        "pair": PairChange,
        "term": TermChange,
    }
    good = TermChange(op="add", source="Star", target="Sao")
    entries = _seen(kinds[change["kind"]].model_validate(change), good)
    assert sorted((e.code, bool(e.changes)) for e in entries) == [("", True), (code, False)]


def test_a_rule_or_a_start_the_model_adds_is_left_to_the_reader() -> None:
    lovers = {"bond": "lovers", "age": "older", "tone": "warm"}
    change = PairChange.model_validate(
        {
            "op": "edit",
            "key": "ada>tom@0.0.0",
            "relation": lovers,
            "start": {"volume": 1, "chapter": 1, "segment": 1},
            "self_term": "em",
        }
    )
    (entry,) = _seen(change, volume=2)
    assert _take([entry], volume=2).effective_edge("ada", "tom", (1, 1, 1)) == _notebook().edges[0]
    keep = TermChange(op="add", source="the", target="the", category="keep")
    assert _take(_seen(keep)).glossary[-1].category == "term"
