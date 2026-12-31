"""Changes to the notebook entry by entry, as a pure function (the route: tests/interfaces/web)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import TypeAdapter

from yomiflow.content.bible.changes import (
    ChangeError,
    NotebookChange,
    apply_changes,
    reshape_person,
)
from yomiflow.content.bible.merge import merge_bibles
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    ScenePov,
    edge_key,
)
from yomiflow.content.bible.xungho import load_rules
from yomiflow.shared.errors import code_of

_CHANGES = TypeAdapter(list[NotebookChange])


def _change(bible: Bible, *changes: dict[str, Any], volume: int = 1) -> Bible:
    parsed = _CHANGES.validate_python(changes)
    return apply_changes(bible, parsed, volume=volume, rules=load_rules())


def _refused(bible: Bible, *changes: dict[str, Any]) -> str:
    before = bible.canonical_json()
    with pytest.raises(ChangeError) as err:
        _change(bible, *changes)
    assert bible.canonical_json() == before
    code = code_of(err.value)
    assert code is not None
    return code[0]


def _cast() -> Bible:
    return Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tom", name="Tom")],
        edges=[
            Edge(src="rin", dst="tom", self_term="em", other_term="anh", source_volume=1),
            Edge(src="tom", dst="rin", self_term="anh", other_term="em", source_volume=1),
        ],
        glossary=[GlossaryEntry(source="Moon Gate", aliases=["月の門"], target="Cổng Trăng")],
    )


def test_a_notebook_written_from_nothing_survives_reading_ahead() -> None:
    written = _change(
        Bible(series="S"),
        {
            "kind": "person",
            "op": "add",
            "name": " 水城 ",
            "gender": "female",
            "aliases": ["Mizuki"],
        },
        {"kind": "person", "op": "add", "name": "青山", "name_vi": "Thanh Sơn"},
        # Someone of the same list, who has no id to go by yet.
        {
            "kind": "pair",
            "op": "add",
            "src": "水城",
            "dst": "青山",
            "self_term": "Tớ",
            "other_term": "cậu",
        },
        {"kind": "term", "op": "add", "source": "生徒会", "target": "Hội học sinh"},
        {"kind": "style", "text": "Câu ngắn."},
    )
    mizuki, aoyama = written.characters
    assert (mizuki.name, mizuki.names(), mizuki.gender) == ("水城", ["水城", "Mizuki"], "female")
    assert mizuki.id != aoyama.id and mizuki.code != aoyama.code
    [pair] = written.edges
    assert (pair.src, pair.dst, pair.self_term, pair.other_term) == (
        mizuki.id,
        aoyama.id,
        "tớ",
        "cậu",
    )
    found = Bible(
        series="S",
        characters=[
            Character(id="mizuki", name="Mizuki", gender="male"),
            Character(id="a", name="青山"),
        ],
        edges=[Edge(src="mizuki", dst="a", self_term="tôi", other_term="anh", source_volume=1)],
        glossary=[GlossaryEntry(source="生徒会", target="Ban cán sự")],
    )
    read = merge_bibles(written, found, volume=1)
    assert len(read.characters) == 2 and read.characters[0].gender == "female"
    assert [(e.self_term, e.other_term) for e in read.edges] == [("tớ", "cậu")]
    assert [g.target for g in read.glossary] == ["Hội học sinh"] and read.style_notes == "Câu ngắn."


def test_an_edited_entry_keeps_what_the_change_leaves_out() -> None:
    old = _cast()
    old.characters[0] = old.characters[0].model_copy(update={"name_vi": "Lâm", "notes": "y tá"})
    new = _change(
        old,
        {
            "kind": "person",
            "op": "edit",
            "key": "rin",
            "aliases": ["Rinny", "rin", "Rinny "],
            "notes": "",
        },
        {"kind": "term", "op": "edit", "key": "月の門", "target": "Nguyệt Môn"},
    )
    rin, term = new.characters[0], new.glossary[0]
    assert (rin.name, rin.aliases, rin.name_vi, rin.notes) == ("Rin", ["Rinny"], "Lâm", "")
    assert (term.names(), term.target) == (["Moon Gate", "月の門"], "Nguyệt Môn")
    assert (rin.status, term.status) == ("confirmed", "confirmed")


def test_a_pair_edited_in_a_later_volume_leaves_the_earlier_ones_alone() -> None:
    old = _cast()
    edit = {"kind": "pair", "op": "edit", "key": edge_key(old.edges[0])}
    new = _change(old, {**edit, "self_term": "tớ", "other_term": "cậu"}, volume=3)

    def said(volume: int) -> tuple[str, str]:
        edge = new.effective_edge("rin", "tom", (volume, 5, 1))
        assert edge is not None
        return edge.self_term, edge.other_term

    assert (said(2), said(3), said(4)) == (("em", "anh"), ("tớ", "cậu"), ("tớ", "cậu"))
    in_first = _change(old, {**edit, "self_term": "tớ", "other_term": "cậu"}, volume=1)
    assert len(in_first.edges) == 2 and in_first.edges[0].status == "pinned"
    # Volume 1 became volume 2: the pair read in it still counts from the very beginning.
    old.edges[0].source_volume = 2
    new = _change(old, {**edit, "self_term": "tớ", "other_term": "cậu"}, volume=2)
    assert (said(1), said(2)) == (("em", "anh"), ("tớ", "cậu"))


def test_a_pair_replaced_by_a_later_one_is_not_edited_from_after_it() -> None:
    """The edit would change volume 1, which the reader is not looking at, and nothing else."""
    old = _cast()
    first = edge_key(old.edges[0])
    later = _change(
        old,
        {"kind": "pair", "op": "edit", "key": first, "self_term": "tớ", "other_term": "cậu"},
        volume=2,
    )
    again = {"kind": "pair", "op": "edit", "key": first, "self_term": "tôi", "other_term": "cậu"}
    with pytest.raises(ChangeError) as err:
        _change(later, again, volume=3)
    assert (code_of(err.value) or [""])[0] == "edge_past"
    # Volume 1 itself may still change it.
    fixed = _change(later, again, volume=1)
    assert [(e.self_term, e.anchor_key()[0]) for e in fixed.edges if e.src == "rin"] == [
        ("tôi", 0),
        ("tớ", 2),
    ]


def test_words_an_older_notebook_holds_do_not_block_the_rest_of_the_pair() -> None:
    old = _cast()
    old.characters[0].gender, old.characters[1].gender = "female", "male"
    old.edges[0].self_term, old.edges[0].other_term = "Rin", "Anh"  # a name, a capital
    edit = {"kind": "pair", "op": "edit", "key": edge_key(old.edges[0])}
    named = _change(old, {**edit, "call_name": "Tomo"}).edges[0]
    assert (named.self_term, named.other_term, named.call_name) == ("Rin", "Anh", "Tomo")
    half = _change(old, {**edit, "other_term": "cậu"}).edges[0]
    assert (half.self_term.lower(), half.other_term) == ("rin", "cậu")
    lovers = {"bond": "lovers", "age": "younger", "tone": "warm"}
    ruled = _change(old, {**edit, "relation": lovers}).edges[0]
    assert ruled.terms_from.startswith("rule:") and ruled.self_term == "em"


def test_a_name_made_the_main_one_is_no_alias_any_more() -> None:
    old = _cast()
    old.characters[0].aliases = ["凛"]
    new = _change(
        old,
        {"kind": "term", "op": "edit", "key": "Moon Gate", "source": "月の門"},
        {"kind": "person", "op": "edit", "key": "rin", "name": "凛"},
    )
    assert new.glossary[0].names() == ["月の門"]
    assert new.characters[0].names() == ["凛"]


def test_a_relation_no_rule_knows_leaves_the_words_to_be_reviewed() -> None:
    old = _cast()
    old.edges[0].terms_from, old.edges[0].status = "rule:lovers", "proposed"
    edit = {"kind": "pair", "op": "edit", "key": edge_key(old.edges[0])}
    unknown = {"bond": "unknown", "age": "unknown", "tone": "unknown"}
    edge = _change(old, {**edit, "relation": unknown}).edges[0]
    assert (edge.self_term, edge.terms_from, edge.status) == ("em", "llm", "confirmed")
    # A name to call by says nothing about the words either.
    named = _change(old, {**edit, "call_name": "Tomo"}).edges[0]
    assert (named.call_name, named.terms_from, named.status) == ("Tomo", "rule:lovers", "confirmed")


def test_both_words_cleared_ask_the_rule_table_or_are_refused() -> None:
    old = _cast()
    old.characters[0].gender, old.characters[1].gender = "female", "male"
    old.edges[0].self_term, old.edges[0].other_term = "tớ", "cậu"
    clear = {
        "kind": "pair",
        "op": "edit",
        "key": edge_key(old.edges[0]),
        "self_term": "",
        "other_term": "",
    }
    assert _refused(old, clear) == "change_words_missing"
    lovers = {"bond": "lovers", "age": "younger", "tone": "warm"}
    edge = _change(old, {**clear, "relation": lovers}).edges[0]
    assert (edge.self_term, edge.other_term, edge.status) == ("em", "anh", "pinned")


def test_the_code_of_a_deleted_person_goes_to_nobody_else() -> None:
    """Notes of translated lines say who speaks by code: Rita would have become their speaker."""
    old = _change(_cast(), {"kind": "style", "text": "x"})  # gives the codes
    rin = old.characters[0].code
    assert rin
    new = _change(
        old,
        {"kind": "person", "op": "delete", "key": "rin"},
        {"kind": "person", "op": "add", "name": "Rita"},
        {"kind": "person", "op": "add", "name": "Rin"},
    )
    assert rin not in [c.code for c in new.characters]
    # And not after a volume was read ahead either.
    merged = merge_bibles(
        new, Bible(series="S", characters=[Character(id="rio", name="Rio")]), volume=2
    )
    assert rin not in [c.code for c in _change(merged, {"kind": "style", "text": "y"}).characters]
    # Nor when the reading brings the code along.
    rio = Character(id="rio", name="Rio", code=rin)
    merged = merge_bibles(new, Bible(series="S", characters=[rio]), volume=2)
    assert rin not in [c.code for c in merged.characters]


def test_a_deleted_pair_takes_the_suggestion_against_it_along() -> None:
    old = _cast()
    old.proposals = [
        Edge(src=a, dst=b, self_term="tôi", other_term="cô")
        for a, b in (("rin", "tom"), ("tom", "rin"))
    ]
    new = _change(old, {"kind": "pair", "op": "delete", "key": edge_key(old.edges[0])})
    assert [p.pair() for p in new.proposals] == [("tom", "rin")]


def test_one_name_in_two_unicode_spellings_is_one_name() -> None:
    old = _cast()
    old.glossary = [GlossaryEntry(source="Caf\u00e9", target="Quán")]
    add = {"kind": "term", "op": "add", "source": "Cafe\u0301", "target": "Tiệm"}
    assert _refused(old, add) == "change_name_taken"


def test_a_relation_alone_takes_the_words_of_the_rule_table() -> None:
    old = _cast()
    old.edges = []
    old.characters[0].gender, old.characters[1].gender = "female", "male"
    lovers = {"bond": "lovers", "age": "younger", "tone": "warm"}
    add = {"kind": "pair", "op": "add", "src": "rin", "dst": "tom", "relation": lovers}
    [edge] = _change(old, add).edges
    assert (edge.self_term, edge.other_term) == ("em", "anh") and edge.terms_from.startswith(
        "rule:"
    )
    [own] = _change(old, {**add, "self_term": "tớ", "other_term": "cậu"}).edges
    assert (own.self_term, own.other_term, own.terms_from) == ("tớ", "cậu", "user")


def test_a_deleted_person_leaves_nothing_behind() -> None:
    old = _cast()
    old.proposals = [Edge(src="tom", dst="rin", self_term="tôi", other_term="cô")]
    old.edges.append(Edge(src="rin", dst="*group", self_term="mình", other_term="các cậu"))
    old.pov = [
        ScenePov(volume=1, chapter=n, scene=0, character=who) for n, who in ((1, "rin"), (2, "tom"))
    ]
    new = _change(old, {"kind": "person", "op": "delete", "key": "rin"})
    assert [c.id for c in new.characters] == ["tom"]
    assert (new.edges, new.proposals) == ([], [])
    assert [p.character for p in new.pov] == ["tom"]


def test_one_entry_is_deleted_and_the_others_stay() -> None:
    old = _cast()
    old.glossary.append(GlossaryEntry(source="moon gate", target="cổng trăng"))  # an old fault
    new = _change(
        old,
        {"kind": "term", "op": "delete", "key": "moon gate"},
        {"kind": "pair", "op": "delete", "key": edge_key(old.edges[1])},
    )
    assert [g.source for g in new.glossary] == ["Moon Gate"]
    assert [e.pair() for e in new.edges] == [("rin", "tom")]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"kind": "person", "op": "add", "name": "  "}, "change_name_missing"),
        ({"kind": "person", "op": "add", "name": "RIN"}, "change_name_taken"),
        ({"kind": "person", "op": "edit", "key": "tom", "aliases": ["rin"]}, "change_name_taken"),
        ({"kind": "person", "op": "edit", "key": "mei", "name": "M"}, "notebook_entry_missing"),
        ({"kind": "term", "op": "add", "source": "Inn"}, "change_target_missing"),
        ({"kind": "term", "op": "add", "source": "月の門", "target": "x"}, "change_name_taken"),
        ({"kind": "term", "op": "delete", "key": "Inn"}, "notebook_entry_missing"),
        ({"kind": "pair", "op": "delete", "key": "rin>mei@0.0.0"}, "edge_missing"),
        ({"kind": "pair", "op": "add", "src": "rin", "dst": "rin"}, "change_pair_self"),
        ({"kind": "pair", "op": "add", "src": "rin", "dst": "mei"}, "notebook_entry_missing"),
        ({"kind": "pair", "op": "add", "src": "Tom", "dst": "Rin"}, "change_pair_exists"),
        ({"kind": "pair", "op": "add", "src": "rin", "dst": "*group"}, "change_words_missing"),
        (
            {"kind": "pair", "op": "add", "src": "rin", "dst": "*group", "self_term": "tớ"},
            "change_words_missing",
        ),
        (
            {"kind": "pair", "op": "edit", "key": "rin>tom@0.0.0", "other_term": "Tom-san"},
            "address_words_invalid",
        ),
    ],
)
def test_a_change_the_notebook_cannot_take(change: dict[str, Any], code: str) -> None:
    # After one it can take: nothing of the list may stay.
    assert _refused(_cast(), {"kind": "style", "text": "x"}, change) == code


def test_deleting_one_of_two_entries_under_one_key_leaves_the_other() -> None:
    bible = _cast()
    bible.edges.append(bible.edges[0].model_copy(update={"self_term": "tớ"}))
    key = "rin>tom@0.0.0"
    gone = _change(bible, {"kind": "pair", "op": "delete", "key": key})
    # The last one was in force, so that is what the reader saw and deleted.
    assert [e.self_term for e in gone.edges if e.src == "rin"] == ["em"]


def test_a_pair_split_in_the_volume_it_was_read_in_leaves_nothing_open() -> None:
    """Volume 1 became volume 2: its pair counts from the start, and a new volume 1 uses it."""
    bible = _cast()
    bible.edges[0] = bible.edges[0].model_copy(update={"source_volume": 2, "doubt": "?"})
    words = {"self_term": "tớ", "other_term": "cậu"}
    edit = {"kind": "pair", "op": "edit", "key": "rin>tom@0.0.0"} | words
    now = _change(bible, edit, volume=2)
    # Reading volume 2 ahead again replaces what it said before, not the words of volume 1.
    again = merge_bibles(now, Bible(series="S"), volume=2)
    first, second = (again.effective_edge("rin", "tom", (n, 1, 1)) for n in (1, 2))
    assert first is not None and second is not None
    assert (first.self_term, first.doubt, second.self_term) == ("em", "", "tớ")


def test_the_code_of_a_deleted_person_names_nobody() -> None:
    """Old notes hold it: somebody called that is not who they were about."""
    bible = _change(_change(_cast()), {"kind": "person", "op": "delete", "key": "rin"})
    assert bible.retired_codes == ["ri"]
    bible = _change(bible, {"kind": "person", "op": "add", "name": "Riku", "aliases": ["ri"]})
    assert bible.character("ri") is None
    assert (found := bible.character("Riku")) is not None and found.code != "ri"


def test_identity_retains_old_code_and_pins_across_anchors() -> None:
    old = Bible(
        series="S",
        characters=[
            Character(id="first", code="bl", name="Blue"),
            Character(id="sky", code="sk", name="Sky"),
            Character(id="bl", code="bc", name="Bl"),
        ],
        edges=[
            Edge(src="sky", dst="bl", self_term="tôi", other_term="cậu", status="pinned"),
            Edge(src="first", dst="bl", self_term="anh", other_term="em", anchor=Anchor(volume=2)),
        ],
    )
    merged, conflicts = reshape_person(old, "first", "sky", split=False)
    assert merged.character("bl") == merged.by_id("sky")
    assert conflicts and merged.effective_edge("sky", "bl", (2, 1, 1)) == old.edges[0]
    old.edges[0].status = "proposed"
    old.edges[1].status = "confirmed"
    old.edges[1].anchor = None
    merged, conflicts = reshape_person(old, "first", "sky", split=False)
    assert conflicts and merged.edges[0].status == "confirmed"

    # Moving an entire history retains later reviewed changes. A later unreviewed
    # guess on the survivor must not mask an earlier reviewed rule on the source.
    old.edges[0].anchor = Anchor(volume=2)
    merged, conflicts = reshape_person(old, "first", "sky", split=False)
    assert conflicts and len(merged.edges) == 1 and merged.edges[0].status == "confirmed"
    old.edges[0].src = "first"
    old.edges[0].status = "pinned"
    merged, conflicts = reshape_person(old, "first", "sky", split=False)
    assert not conflicts and len(merged.edges) == 2
    assert merged.effective_edge("sky", "bl", (2, 1, 1)) == merged.edges[1]
