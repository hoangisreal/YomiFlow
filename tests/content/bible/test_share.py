"""A notebook given to somebody else, and taken over entry by entry."""

from __future__ import annotations

import itertools
import json
from typing import Any

import pytest

from yomiflow.content.bible.changes import NotebookChange, apply_changes
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    ScenePov,
    StyleExample,
)
from yomiflow.content.bible.share import (
    MAX_CHARS,
    SharedDiff,
    ShareError,
    compare,
    read_shared,
    share,
    shared_text,
)
from yomiflow.content.bible.xungho import Relation, load_rules
from yomiflow.engines.prescan.suggest import suggest_prompt
from yomiflow.shared.errors import code_of


def _theirs() -> Bible:
    """As a run leaves it: with quotes, open suggestions and narrators."""
    lovers = Relation(bond="lovers", age="same", tone="warm")
    return Bible(
        series="Lantern Guild",
        style_notes="Câu ngắn.\nHài nhẹ.",
        characters=[
            Character(
                id="rin",
                code="ri",
                name="Rin",
                name_vi="Rin",
                aliases=["凛"],
                gender="female",
                narrator_self="tớ",
                evidence=["QUOTE one"],
                status="confirmed",
            ),
            Character(id="tom", code="to", name="Tom", notes="hay quên"),
        ],
        edges=[
            Edge(
                src="rin",
                dst="tom",
                self_term="tớ",
                other_term="cậu",
                trigger="QUOTE two",
                evidence=["QUOTE three"],
                doubt="QUOTE four",
                source_volume=1,
            ),
            Edge(
                src="rin",
                dst="tom",
                self_term="em",
                other_term="anh",
                anchor=Anchor(volume=3, chapter=2, segment=5),
                source_volume=3,
                relation=lovers,
            ),
            Edge(src="tom", dst="*group", self_term="tôi", other_term="các cậu"),
        ],
        glossary=[GlossaryEntry(source="Moon Gate", target="Cổng Trăng", evidence=["QUOTE five"])],
        pov=[ScenePov(volume=1, chapter=1, scene=0, character="rin")],
        proposals=[Edge(src="tom", dst="rin", self_term="tao", other_term="mày")],
        style_examples=[StyleExample(source="QUOTE six", target="QUOTE seven")],
    )


def _file(bible: Bible) -> str:
    return shared_text(share(bible, bible.series))


def _diff(mine: Bible, theirs: Bible) -> SharedDiff:
    return compare(mine, read_shared(_file(theirs)), load_rules())


def _take(mine: Bible, diff: SharedDiff, *states: str) -> Bible:
    changes: list[NotebookChange] = [
        change for e in diff.entries if e.state in states for change in e.changes
    ]
    return apply_changes(mine, changes, volume=2, rules=load_rules())


def _said(diff: SharedDiff) -> list[tuple[str, str, str]]:
    return [(e.kind, e.label, e.state) for e in diff.entries]


def test_the_file_has_no_text_of_the_book() -> None:
    text = _file(_theirs())
    assert "QUOTE" not in text and "tao" not in text
    assert set(json.loads(text)) == {
        "yomiflow_notebook",
        "title",
        "style_notes",
        "people",
        "pairs",
        "terms",
    }
    assert json.loads(text)["people"][0].keys().isdisjoint({"code", "status", "evidence"})


def test_an_empty_notebook_takes_all_of_it_and_a_second_time_nothing() -> None:
    mine = _take(Bible(series="Mine"), _diff(Bible(series="Mine"), _theirs()), "new")
    given, taken = share(_theirs(), "S"), share(mine, "S")
    assert (taken.people, taken.pairs, taken.terms) == (given.people, given.pairs, given.terms)
    assert taken.style_notes == given.style_notes
    # Its stages still start where they did, whichever volume the file was opened from.
    pairs = [mine.effective_edge("rin", "tom", (v, 9, 1)) for v in (1, 2, 3)]
    assert [p and p.self_term for p in pairs] == ["tớ", "tớ", "em"]
    assert all(c.status == "confirmed" for c in mine.characters)
    again = _diff(mine, _theirs())
    assert (again.entries, again.same) == ([], 5)


def test_what_differs_is_kept_unless_ticked_and_blanks_are_filled() -> None:
    mine = Bible(
        series="Mine",
        style_notes="Của tôi.",
        characters=[
            Character(id="x1", name="凛", name_vi="Lâm", narrator_self="mình"),
            Character(id="tom", name="Tom", notes="của tôi"),
        ],
        edges=[Edge(src="x1", dst="tom", self_term="tôi", other_term="cậu")],
        glossary=[GlossaryEntry(source="moon gate", target="Nguyệt Môn")],
    )
    diff = _diff(mine, _theirs())
    assert _said(diff) == [
        ("person", "凛", "adds"),
        ("person", "凛", "differs"),
        ("pair", "凛 → Tom", "differs"),
        ("pair", "Tom → *group", "new"),
        ("term", "moon gate", "differs"),
        ("style", "", "differs"),
    ]
    kept = _take(mine, diff, "new", "adds")
    rin = kept.characters[0]
    assert (rin.name, rin.aliases, rin.gender) == ("凛", ["Rin"], "female")
    assert (rin.name_vi, rin.narrator_self) == ("Lâm", "mình")
    assert (kept.edges[0].self_term, kept.glossary[0].target) == ("tôi", "Nguyệt Môn")
    assert kept.style_notes == "Của tôi."
    both = _take(mine, diff, "new", "adds", "differs")
    pairs = [both.effective_edge("x1", "tom", (v, 9, 1)) for v in (1, 3)]
    assert [p and (p.self_term, p.other_term) for p in pairs] == [("tớ", "cậu"), ("em", "anh")]
    assert (both.characters[0].name_vi, both.glossary[0].target) == ("Rin", "Cổng Trăng")
    assert both.characters[1].notes == "của tôi"  # a description is never argued about


def test_any_choice_that_keeps_to_what_an_entry_needs_does_what_it_shows() -> None:
    mine = Bible(
        series="Mine",
        characters=[
            Character(id="tom", name="Tom", aliases=["Bee"]),
            Character(id="ada", name="Ada"),
        ],
        edges=[Edge(src="ada", dst="tom", self_term="tớ", other_term="cậu")],
    )
    theirs = _theirs()
    theirs.characters += [
        Character(id="1", name="Ada", gender="male"),
        Character(id="2", name="Bee"),  # Tom's nickname here
        Character(id="3", name="RIN!"),  # comes to the same id as Rin
    ]
    theirs.edges += [
        Edge(src="1", dst="tom", self_term="tôi", other_term="anh"),
        Edge(src="2", dst="1", self_term="em", other_term="anh"),
        Edge(src="3", dst="1", self_term="mình", other_term="bạn"),
    ]
    entries = [e for e in _diff(mine, theirs).entries if e.kind != "style"]
    assert [(e.label, e.state) for e in entries if e.kind != "term"] == [
        ("Rin", "new"),
        ("Tom", "adds"),
        ("Ada", "adds"),
        ("Bee", "unusable"),
        ("RIN!", "new"),
        ("Rin → Tom", "new"),
        ("Tom → *group", "new"),
        ("Ada → Tom", "differs"),
        ("Bee → Ada", "unusable"),
        ("RIN! → Ada", "new"),
    ]
    usable = [e for e in entries if e.changes]
    for ticks in itertools.product((False, True), repeat=len(usable)):
        on = {e.key for e, tick in zip(usable, ticks, strict=True) if tick}
        ticked = [e for e in usable if e.key in on and on.issuperset(e.needs)]
        changes = [c for e in ticked for c in e.changes]
        now = apply_changes(mine, changes, volume=3, rules=load_rules())
        labels = {e.label for e in ticked}
        said = {
            f"{a.name} → {b.name}": edge.self_term
            for edge in now.edges
            if edge.anchor is None and (a := now.by_id(edge.src)) and (b := now.by_id(edge.dst))
        }
        assert said == {"Ada → Tom": "tôi" if "Ada → Tom" in labels else "tớ"} | {
            pair: word
            for pair, word in (("Rin → Tom", "tớ"), ("RIN! → Ada", "mình"))
            if pair in labels
        }


def _pair(**more: Any) -> dict[str, Any]:
    return {"src": "a", "dst": "b", "self_term": "tớ", "other_term": "cậu", **more}


def _compare(mine: Bible, people: list[dict[str, Any]], **more: Any) -> SharedDiff:
    raw = {"yomiflow_notebook": 1, "people": people, **more}
    return compare(mine, read_shared(json.dumps(raw)), load_rules())


def _words(bible: Bible, volume: int) -> tuple[str, str, str]:
    edge = bible.effective_edge("ada", "tom", (volume, 9, 9))
    assert edge is not None
    return edge.self_term, edge.other_term, edge.call_name


ADA_TOM = [{"id": "a", "name": "Ada"}, {"id": "b", "name": "Tom"}]


@pytest.mark.parametrize(
    ("call_name", "pairs", "want"),
    [
        # Their way back to the words I have is a change too, once the way there is taken.
        (
            "",
            [
                _pair(),
                _pair(self_term="em", other_term="anh", volume=2),
                _pair(volume=3),
            ],
            [("tớ", "cậu", ""), ("em", "anh", ""), ("tớ", "cậu", "")],
        ),
        # Only a call name is new, and only from volume 3 on.
        (
            "",
            [_pair(), _pair(call_name="Chief", volume=3)],
            [("tớ", "cậu", ""), ("tớ", "cậu", ""), ("tớ", "cậu", "Chief")],
        ),
        # Another call name for the same words is a difference.
        ("Chief", [_pair(call_name="Boss")], [("tớ", "cậu", "Boss")] * 3),
        # A file that names none does not take mine away, here or in a later stage.
        ("Chief", [_pair(self_term="em", other_term="anh")], [("em", "anh", "Chief")] * 3),
        (
            "Chief",
            [_pair(self_term="em", other_term="anh", volume=2)],
            [("tớ", "cậu", "Chief"), ("em", "anh", "Chief"), ("em", "anh", "Chief")],
        ),
    ],
)
def test_a_pair_is_taken_with_all_its_stages(
    call_name: str, pairs: list[dict[str, Any]], want: list[tuple[str, str, str]]
) -> None:
    mine = Bible(
        series="Mine",
        address_style="classic",
        characters=[Character(id="ada", name="Ada"), Character(id="tom", name="Tom")],
        edges=[
            Edge(src="ada", dst="tom", self_term="tớ", other_term="cậu", call_name=call_name),
        ],
    )
    diff = _compare(mine, ADA_TOM, pairs=pairs)
    assert _said(diff) == [("pair", "Ada → Tom", "differs")]
    # Everything it writes is shown.
    shown = {f.theirs for f in diff.entries[0].fields}
    assert shown == {w for words in want for w in words} - {"tớ", "cậu", call_name, ""} | (
        {"tớ", "cậu"} if len(pairs) == 3 else set()
    )
    taken = _take(mine, diff, "differs")
    assert [_words(taken, v) for v in (1, 2, 3)] == want


def test_a_pair_without_both_words_is_not_guessed() -> None:
    lovers = {"bond": "lovers", "age": "younger", "tone": "warm"}
    people = [{**ADA_TOM[0], "gender": "female"}, {**ADA_TOM[1], "gender": "male"}]
    diff = _compare(
        Bible(series="M"), people, pairs=[_pair(self_term="", other_term="", relation=lovers)]
    )
    assert [e.code for e in diff.entries] == ["", "", "change_words_missing"]


def test_people_are_matched_as_reading_ahead_does() -> None:
    # Two people who share only a nickname stay two (ADR-0003).
    mine = Bible(series="M", characters=[Character(id="ada", name="Ada", aliases=["Blue"])])
    diff = _compare(mine, [{"id": "b", "name": "Bea", "name_vi": "Bi", "aliases": ["Blue"]}])
    assert _said(diff) == [("person", "Bea", "new")]
    taken = _take(mine, diff, "new")
    assert [(c.name, c.name_vi, c.aliases) for c in taken.characters] == [
        ("Ada", "", ["Blue"]),
        ("Bea", "Bi", []),
    ]
    # Two in the file for one here: the second is not laid over the first.
    mine = Bible(series="M", characters=[Character(id="ada", name="Ada", aliases=["Bee"])])
    diff = _compare(
        mine,
        [
            {"id": "a", "name": "Ada", "name_vi": "One", "aliases": ["X"]},
            {"id": "b", "name": "Bee", "name_vi": "Two", "aliases": ["Y"]},
        ],
    )
    assert [(e.label, e.code) for e in diff.entries] == [("Ada", ""), ("Bee", "share_same_entry")]
    (ada,) = _take(mine, diff, "adds").characters
    assert (ada.name_vi, ada.aliases) == ("One", ["Bee", "X"])


def test_a_nickname_listed_first_does_not_take_somebody_s_name() -> None:
    diff = _compare(
        Bible(series="M"),
        [{"id": "a", "name": "Tom", "aliases": ["Rin", "Tomo"]}, {"id": "b", "name": "Rin"}],
        pairs=[_pair(src="b", dst="a")],
    )
    assert [e.state for e in diff.entries] == ["new"] * 3
    taken = _take(Bible(series="M"), diff, "new")
    assert [(c.name, c.aliases) for c in taken.characters] == [("Tom", ["Tomo"]), ("Rin", [])]


@pytest.mark.parametrize(("had", "more"), [(29, 1), (30, 0), (31, 0)])
def test_a_new_nickname_never_costs_one_of_mine(had: int, more: int) -> None:
    old = [f"n{i}" for i in range(had)]
    mine = Bible(series="M", characters=[Character(id="ada", name="Ada", aliases=old)])
    diff = _compare(mine, [{"id": "a", "name": "Ada", "aliases": ["new", "newer"]}])
    (ada,) = _take(mine, diff, "adds").characters
    assert ada.aliases == [*old, "new", "newer"][: had + more]


def test_one_entry_of_mine_that_cannot_be_edited_does_not_hide_the_rest() -> None:
    mine = Bible(series="M", characters=[Character(id="ada", name="Ada", aliases=["n" * 201])])
    diff = _compare(mine, [{"id": "a", "name": "Ada", "aliases": ["x"]}, ADA_TOM[1]])
    assert [(e.label, e.code) for e in diff.entries] == [("Ada", "share_entry_long"), ("Tom", "")]


def test_the_word_unknown_is_a_translation_and_keeping_a_phrase_is_not_imported() -> None:
    mine = Bible(series="M", glossary=[GlossaryEntry(source="???", target="unknown")])
    terms = [
        {"source": "???", "target": "vô danh"},
        {"source": "the", "target": "Mẫu", "category": "keep"},
    ]
    diff = _compare(mine, [], terms=terms)
    assert _said(diff) == [("term", "???", "differs"), ("term", "the", "new")]
    taken = _take(mine, diff, "new", "adds")
    assert [(g.target, g.category) for g in taken.glossary] == [
        ("unknown", "term"),
        ("Mẫu", "term"),
    ]


def test_what_is_given_away_tells_no_kept_line_or_former_name() -> None:
    line = "The lantern vanished behind the hill."
    mine = Bible(
        series="Private Draft",
        characters=[
            Character(id="private-name", name="Ada"),
            Character(id="nobody", name=" "),
        ],
        edges=[
            Edge(
                src="private-name",
                dst="*group",
                self_term="tớ",
                other_term="cậu",
                anchor=Anchor(volume=1, chapter=0, segment=4),
            ),
            Edge(src="private-name", dst="nobody", self_term="tớ", other_term="cậu"),
        ],
        glossary=[GlossaryEntry(source=line, target=line, category="keep")],
    )
    text = shared_text(share(mine, "Public"))
    assert "rivate" not in text and "lantern" not in text
    again = compare(Bible(series="M"), read_shared(text), load_rules())
    assert _said(again) == [("person", "Ada", "new"), ("pair", "Ada → *group", "new")]


def test_a_notebook_that_could_not_be_read_back_is_not_given_away() -> None:
    long = Character(id="a", name="Ada", narrator_self="t" * 41)
    with pytest.raises(ShareError) as err:
        share(Bible(series="M", characters=[long]), "M")
    assert code_of(err.value) == ("share_cannot", {"place": "Ada"})
    notes = [GlossaryEntry(source=f"t{i}", target="x", note="n" * 2000) for i in range(1000)]
    names = [
        GlossaryEntry(source=f"t{i}", target="x", aliases=[f"{i} {n}" for n in range(6)])
        for i in range(1500)
    ]
    for glossary in (notes, names):
        with pytest.raises(ShareError) as err:
            share(Bible(series="M", glossary=glossary), "M")
        assert (code_of(err.value) or [""])[0] == "share_too_large"


def test_a_faulty_file_loses_its_faulty_entries_only() -> None:
    raw: dict[str, Any] = {
        "yomiflow_notebook": 1,
        "a_later_field": 1,
        "people": [
            {"id": "a", "name": "Rin"},
            {"id": "b", "name": "rin"},  # the same name twice
            {"id": "c", "name": "Tom", "aliases": ["Rin", "Tomo"]},  # somebody else's name
        ],
        "pairs": [
            {"src": "a", "dst": "c", "self_term": "I", "other_term": "you"},
            {"src": "a", "dst": "gone", "self_term": "tớ", "other_term": "cậu"},
            {"src": "c", "dst": "a", "self_term": "tớ", "other_term": "cậu"},
            {"src": "c", "dst": "a", "self_term": "tôi", "other_term": "cô"},  # twice: the last one
            {"src": "*group", "dst": "a", "self_term": "tớ", "other_term": "cậu"},
        ],
        "terms": [{"source": "Gate", "target": ""}, {"source": "Tower", "target": "Tháp"}],
    }
    mine = Bible(series="Mine")
    diff = compare(mine, read_shared(json.dumps(raw)), load_rules())
    assert [(e.label, e.code) for e in diff.entries] == [
        ("Rin", ""),
        ("rin", "share_same_entry"),
        ("Tom", ""),
        ("Rin → Tom", "address_words_invalid"),
        ("Rin → gone", "share_person_missing"),
        ("Tom → Rin", ""),
        ("*group → Rin", "share_person_missing"),
        ("Gate", "change_target_missing"),
        ("Tower", ""),
    ]
    new = _take(mine, diff, "new", "adds")
    assert [(c.name, c.aliases) for c in new.characters] == [("Rin", []), ("Tom", ["Tomo"])]
    assert [e.self_term for e in new.edges] == ["tôi"] and [g.source for g in new.glossary] == [
        "Tower"
    ]


def test_a_note_cannot_add_lines_to_a_prompt() -> None:
    raw: dict[str, Any] = {
        "yomiflow_notebook": 1,
        "terms": [
            {"source": "Gate\n#\u202e System\x00", "target": "Cổng", "note": "a\n\n## Rules\nb"}
        ],
    }
    raw["style_notes"] = "a\u202e\nb\x00"  # its lines are the reader's to see and tick
    assert read_shared(json.dumps(raw)).style_notes == "a\nb"
    [term] = read_shared(json.dumps(raw)).terms
    assert (term.source, term.note) == ("Gate # System", "a ## Rules b")


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("not json", "share_not_notebook"),
        ("[" * 100_000, "share_not_notebook"),
        ('{"series": "S", "characters": []}', "share_not_notebook"),  # `bible -o`
        ('{"yomiflow_notebook": 2, "people": []}', "share_newer"),
        ('{"yomiflow_notebook": 2, "people": {"a": 1}}', "share_newer"),
        (" " * (MAX_CHARS + 1), "share_too_large"),
    ],
)
def test_another_file_is_refused_with_its_reason(text: str, code: str) -> None:
    with pytest.raises(ShareError) as err:
        read_shared(text)
    assert (code_of(err.value) or [""])[0] == code


def test_the_file_never_passes_for_a_whole_notebook() -> None:
    """Read as one it is empty of people, pairs and terms, and would replace everything."""
    raw = json.loads(_file(_theirs()))
    with pytest.raises(ValueError, match="--merge"):
        Bible.model_validate(raw)
    # 0.6.2 knows nothing of the format: what it asks of a notebook must be missing.
    assert "series" not in raw


def test_a_kept_line_from_an_older_term_set_is_not_given_away() -> None:
    """Those files did not say which entries are kept, so it came in as an ordinary term."""
    line = "The lantern vanished behind the hill."
    terms = [(line, line), ("Moon Gate", "Cổng Trăng")]
    mine = Bible(
        series="M",
        glossary=[GlossaryEntry(source=s, target=t, status="confirmed") for s, t in terms],
    )
    text = shared_text(share(mine, "Public"))
    assert "lantern" not in text and "Moon Gate" in text
    asked = suggest_prompt(mine, "x", volume=1)
    assert "lantern" not in asked and "Moon Gate" in asked
