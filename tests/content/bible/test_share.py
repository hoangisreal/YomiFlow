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
)
from yomiflow.content.bible.xungho import Relation, load_rules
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
    return share(bible).model_dump_json(exclude_defaults=True)


def _diff(mine: Bible, theirs: Bible) -> SharedDiff:
    return compare(mine, read_shared(_file(theirs)), load_rules())


def _take(mine: Bible, diff: SharedDiff, *states: str) -> Bible:
    changes: list[NotebookChange] = [
        e.change for e in diff.entries if e.change is not None and e.state in states
    ]
    return apply_changes(mine, changes, volume=2, rules=load_rules())


def _said(diff: SharedDiff) -> list[tuple[str, str, str]]:
    return [(e.kind, e.label, e.state) for e in diff.entries]


def test_the_file_has_no_text_of_the_book() -> None:
    text = _file(_theirs())
    assert "QUOTE" not in text and "tao" not in text
    assert set(json.loads(text)) == {
        "yomiflow_notebook",
        "series",
        "style_notes",
        "people",
        "pairs",
        "terms",
    }
    assert json.loads(text)["people"][0].keys().isdisjoint({"code", "status", "evidence"})


def test_an_empty_notebook_takes_all_of_it_and_a_second_time_nothing() -> None:
    mine = _take(Bible(series="Mine"), _diff(Bible(series="Mine"), _theirs()), "new")
    given, taken = share(_theirs()), share(mine)
    assert (taken.people, taken.pairs, taken.terms) == (given.people, given.pairs, given.terms)
    assert taken.style_notes == given.style_notes
    # Its stages still start where they did, whichever volume the file was opened from.
    pairs = [mine.effective_edge("rin", "tom", (v, 9, 1)) for v in (1, 2, 3)]
    assert [p and p.self_term for p in pairs] == ["tớ", "tớ", "em"]
    assert all(c.status == "confirmed" for c in mine.characters)
    again = _diff(mine, _theirs())
    assert (again.entries, again.same) == ([], 6)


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
        ("pair", "凛 → Tom", "differs"),  # from volume 3 on, over what is said from volume 1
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


def test_any_choice_that_keeps_to_what_an_entry_needs_can_be_saved() -> None:
    mine = Bible(series="Mine", characters=[Character(id="tom", name="Tom")])
    entries = _diff(mine, _theirs()).entries
    assert len(entries) == 7  # Rin, a note on Tom, three pairs, a term, the style
    assert [e.needs for e in entries if e.kind == "pair"] == [[0], [0], []]
    for ticks in itertools.product((False, True), repeat=len(entries)):
        changes = [
            e.change
            for e, on in zip(entries, ticks, strict=True)
            if on and all(ticks[n] for n in e.needs) and e.change is not None
        ]
        apply_changes(mine, changes, volume=3, rules=load_rules())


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
            {"src": "c", "dst": "a", "self_term": "tôi", "other_term": "cô"},  # twice
        ],
        "terms": [{"source": "Gate", "target": ""}, {"source": "Tower", "target": "Tháp"}],
    }
    mine = Bible(series="Mine")
    diff = compare(mine, read_shared(json.dumps(raw)), load_rules())
    assert [(e.label, e.code) for e in diff.entries] == [
        ("Rin", ""),
        ("rin", "change_name_taken"),
        ("Tom", ""),
        ("Rin → Tom", "address_words_invalid"),
        ("Rin → gone", "notebook_entry_missing"),
        ("Tom → Rin", ""),
        ("Tom → Rin", "change_pair_exists"),
        ("Gate", "change_target_missing"),
        ("Tower", ""),
    ]
    new = _take(mine, diff, "new", "adds")
    assert [(c.name, c.aliases) for c in new.characters] == [("Rin", []), ("Tom", ["Tomo"])]
    assert len(new.edges) == 1 and [g.source for g in new.glossary] == ["Tower"]


def test_a_note_cannot_add_lines_to_a_prompt() -> None:
    raw = {
        "yomiflow_notebook": 1,
        "terms": [{"source": "Gate\n# System", "target": "Cổng", "note": "a\n\n## Rules\nb"}],
    }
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
