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
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    ScenePov,
)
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


def _again(bible: Bible, *changes: NotebookChange, volume: int = 1) -> list[SharedEntry]:
    people = {c.id: c.name for c in _notebook().characters}
    return proposed_entries(bible, changes, volume=volume, rules=load_rules(), people=people)


def test_two_new_people_whose_names_make_the_same_id_stay_two() -> None:
    entries = _seen(
        PersonChange(op="add", name="水城"),
        PersonChange(op="add", name="青山"),
        PairChange(op="add", src="青山", dst="tom", self_term="em", other_term="anh"),
    )
    assert [e.label for e in entries] == ["水城", "青山", "青山 → Tom"]
    assert entries[2].needs == [entries[1].key]
    now = _take(entries[1:])  # the first one is not wanted
    assert [c.name for c in now.characters[2:]] == ["青山"]
    assert now.edges[-1].src == now.characters[2].id


def test_a_stage_of_a_pair_that_goes_is_a_deletion_and_shows_its_words() -> None:
    bible = _notebook()
    later = Anchor(volume=2, chapter=1, segment=1)
    bible.edges.append(
        Edge(src="ada", dst="tom", self_term="em", other_term="anh", anchor=later, source_volume=2)
    )
    (entry,) = _again(bible, PairChange(op="delete", key="ada>tom@2.1.1"), volume=2)
    assert entry.state == "deleted"
    assert _fields(entry) == [("self_term", "em", "tớ"), ("other_term", "anh", "cậu")]


def test_two_entries_that_want_one_name_cannot_both_be_taken() -> None:
    entries = _seen(
        PersonChange(op="add", name="Yui", aliases=["Aoyama"]),
        PersonChange(op="add", name="Rin", aliases=["Aoyama"]),
        PairChange(op="add", src="Rin", dst="tom", self_term="em", other_term="anh"),
        TermChange(op="add", source="Star", target="Sao"),
    )
    assert [(e.label, e.code) for e in entries] == [
        ("Yui", ""),
        ("Rin", "change_name_taken"),
        ("Rin → Tom", "proposal_entry_missing"),
        ("Star", ""),
    ]
    assert _take(entries).characters[-1].name == "Yui"


def test_an_id_given_again_does_not_pass_for_the_person_asked_about() -> None:
    bible = _notebook()
    bible.characters[1] = Character(id="tom", name="Tomoe")
    note = PersonChange(op="edit", key="tom", name_vi="Tôm")
    pair = PairChange(op="edit", key="ada>tom@0.0.0", self_term="em")
    assert [e.code for e in _again(bible, note, pair)] == ["proposal_entry_missing"] * 2
    # Nor does somebody whose name is that id.
    bible.characters.append(Character(id="tom-2", name="tom"))
    assert [e.code for e in _again(bible, note, pair)] == ["proposal_entry_missing"] * 2
    del bible.characters[2]
    # The same person under a new name, their own or the one asked for, is still the one.
    bible.characters[1] = Character(id="tom", name="Thomas", aliases=["Tom"])
    assert [e.state for e in _again(bible, note, pair)] == ["differs"] * 2
    bible.characters[1] = Character(id="tom", name="Tomás")
    rename = PersonChange(op="edit", key="tom", name="Tomás")
    by_name = PairChange(op="add", src="Tom", dst="Ada", self_term="anh", other_term="em")
    assert [(e.label, e.state) for e in _again(bible, rename, by_name)] == [
        ("Tomás → Ada", "differs")
    ]


def test_a_pair_taken_from_a_later_volume_on_is_not_offered_again() -> None:
    change = PairChange(op="edit", key="ada>tom@0.0.0", self_term="em", other_term="anh")
    now = _take(_seen(change, volume=3), volume=3)
    assert _again(now, change, volume=3) == []


def test_what_is_shown_is_all_that_changes() -> None:
    bible = _notebook()
    bible.characters[0].aliases = ["A", "Bee"]
    bible.glossary.append(GlossaryEntry(source="+ gate", target="Cổng"))
    joined, new, old = _again(
        bible,
        PersonChange(op="edit", key="ada", aliases=["A, Bee"]),
        TermChange(op="add", source="Gate", target="Cửa"),
        TermChange(op="edit", key="+ gate", target="Cổng cộng"),
    )
    assert [f.name for f in joined.fields] == ["aliases"]
    assert (new.label, len(new.changes), old.label, len(old.changes)) == ("Gate", 1, "+ gate", 1)
    # Cleared words would be picked by the rule table, by what else is ticked.
    (cleared,) = _seen(PairChange(op="add", src="tom", dst="*group", self_term="", other_term=""))
    assert cleared.code == "change_words_missing"
    assert _seen(PairChange(op="edit", key="ada>tom@0.0.0", self_term="", other_term="")) == []


def test_a_phrase_kept_as_it_is_is_neither_changed_nor_named_by_the_entry() -> None:
    bible = _notebook()
    line = "The Moon was full."
    bible.glossary.append(
        GlossaryEntry(source=line, target=line, category="keep", aliases=["Luna"])
    )
    (entry,) = _again(bible, TermChange(op="add", source="Luna", target="Trăng"))
    assert (entry.label, entry.code, entry.changes) == ("Luna", "change_name_taken", [])


def test_what_a_model_writes_adds_no_line_to_a_prompt() -> None:
    entries = _seen(
        PersonChange(op="add", name="Mira\n- to | Tom", notes="một\nhai \u202e"),
        TermChange(op="edit", key="Moon Gate", note="x\n- A → Y"),
        StyleChange(text="Câu dài.\nÍt dấu phẩy."),
    )
    now = _take(entries)
    assert (now.characters[-1].name, now.characters[-1].notes) == ("Mira - to | Tom", "một hai")
    assert now.glossary[0].note == "x - A → Y"
    assert now.style_notes == "Câu dài.\nÍt dấu phẩy."


def test_a_narrator_who_goes_says_how_many_chapters_lose_them() -> None:
    bible = _notebook()
    scenes = [(1, 1), (1, 2), (2, 1)]  # two of them in one chapter
    bible.pov = [ScenePov(volume=1, chapter=c, scene=s, character="ada") for c, s in scenes]
    (entry,) = _again(bible, PersonChange(op="delete", key="ada"))
    assert ("chapters", "2", "") in _fields(entry)


def test_a_name_somebody_had_when_asked_leads_to_nobody_else() -> None:
    bible = _notebook()
    bible.characters[1] = Character(id="tom", name="Thomas")
    bible.characters.append(Character(id="tom-2", name="Tom"))
    by_name = PersonChange(op="edit", key="Tom", notes="x")
    pair = PairChange(op="add", src="Tom", dst="Ada", self_term="anh", other_term="em")
    assert [e.code for e in _again(bible, by_name, pair)] == ["proposal_entry_missing"] * 2
    # Nor does the name the edit itself gives.
    bible.characters[2].name = "New"
    renamed = PersonChange(op="edit", key="tom", name="New", notes="x")
    assert [e.code for e in _again(bible, renamed)] == ["proposal_entry_missing"]


@pytest.mark.parametrize("op", ["edit", "add"])
def test_a_pair_told_in_two_parts_is_one_change(op: str) -> None:
    where = {"key": "ada>tom@0.0.0"} if op == "edit" else {"src": "Ada", "dst": "Tom"}
    both = [
        PairChange.model_validate({"op": op, **where, **part})
        for part in ({"self_term": "em"}, {"other_term": "anh", "call_name": "Tommy"})
    ]
    (entry,) = _seen(*both, volume=3)
    assert _fields(entry) == [
        ("self_term", "tớ", "em"),
        ("other_term", "cậu", "anh"),
        ("call_name", "", "Tommy"),
    ]
    now = _take([entry], volume=3)
    assert [e.self_term for e in now.edges if e.src == "ada"] == ["tớ", "em"]


def test_a_new_name_once_taken_is_not_offered_again_however_the_old_one_was_written() -> None:
    bible = _notebook()
    bible.characters[1].name = "Thomas"
    for key in ("tom", "Tom", "TOM"):
        assert _again(bible, PersonChange(op="edit", key=key, name="Thomas")) == []
