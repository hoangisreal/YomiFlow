"""Changes to the notebook entry by entry: the pure core and the route the app calls."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.changes import ChangeError, NotebookChange, apply_changes
from yomiflow.content.bible.io import load_bible, save_bible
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
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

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


@pytest.fixture
def app(tmp_path: Path) -> Iterator[tuple[TestClient, Settings, int]]:
    settings = Settings(data_dir=tmp_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    with TestClient(create_app(settings), base_url="http://localhost") as client:
        yield client, settings, vid


def test_the_app_changes_a_notebook_nobody_read_ahead(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, _settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    revision = client.get(url).json()["revision"]
    add = [{"kind": "person", "op": "add", "name": n} for n in ("Rin", "Tom")]
    saved = client.post(f"{url}/changes", json={"changes": add, "revision": revision})
    assert saved.status_code == 200 and saved.json()["changed_characters"] == ["rin", "tom"]
    seen = client.get(url).json()
    assert [c["name"] for c in seen["bible"]["characters"]] == ["Rin", "Tom"]
    assert seen["revision"] == saved.json()["revision"]
    # From what another window still shows.
    late = client.post(f"{url}/changes", json={"changes": add[:1], "revision": revision})
    assert (late.status_code, late.json()["code"]) == (409, "bible_changed")
    twice = client.post(f"{url}/changes", json={"changes": add, "revision": seen["revision"]})
    assert (twice.status_code, twice.json()["code"]) == (422, "change_name_taken")
    assert client.get(url).json()["revision"] == seen["revision"]
    typo = {"changes": [{"kind": "term", "op": "add", "word": "x"}], "revision": seen["revision"]}
    assert client.post(f"{url}/changes", json=typo).status_code == 422
    gone = {"changes": add, "revision": "x"}
    assert client.post("/api/v1/volumes/999/bible/changes", json=gone).status_code == 404


def test_an_old_fault_does_not_keep_the_rest_from_being_edited(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    broken = _cast()
    broken.edges.append(
        Edge(src="ghost", dst="tom", self_term="ta", other_term="ngươi", anchor=Anchor(chapter=2))
    )
    with open_db(settings.db_path) as conn, transaction(conn):
        series = repo.get_volume(conn, vid).series_id
        save_bible(conn, series, broken)
    url = f"/api/v1/volumes/{vid}/bible"
    body = {
        "changes": [{"kind": "term", "op": "delete", "key": "Moon Gate"}],
        "revision": client.get(url).json()["revision"],
    }
    assert client.post(f"{url}/changes", json=body).status_code == 200
    with open_db(settings.db_path) as conn:
        assert load_bible(conn, series).glossary == []


def _translate(settings: Settings, texts: dict[int, str]) -> None:
    with open_db(settings.db_path) as conn, transaction(conn):
        for sid, text in texts.items():
            repo.write_machine_translation(
                conn, segment_id=sid, text=text, origin="llm", model="m", cache_key=None, notes=""
            )


def test_a_changed_term_is_checked_in_the_lines_already_translated(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    term = {"kind": "term", "op": "add", "source": "guild hall", "target": "hội quán"}

    def change(*changes: dict[str, Any]) -> None:
        body = {"changes": changes, "revision": client.get(url).json()["revision"]}
        assert client.post(f"{url}/changes", json=body).status_code == 200

    def found() -> list[tuple[int | None, str]]:
        issues = client.get(f"/api/v1/volumes/{vid}/issues").json()
        return [(i["segment_id"], i["code"]) for i in issues]

    # Nothing is translated: an entry written first must not list the whole book as missing.
    change(term)
    assert found() == []
    with open_db(settings.db_path) as conn:
        lines = repo.list_segments(conn, volume_id=vid)
    hall = next(s.id for s in lines if "guild hall" in s.plain_text)
    _translate(settings, {hall: "Phòng hội thơm mùi bánh mì."})
    change({**term, "op": "edit", "key": "guild hall", "note": "ở quảng trường"})
    assert found() == [(hall, "glossary")]
    before = client.get(url).json()["bible"]
    change({"kind": "term", "op": "delete", "key": "guild hall"})
    assert found() == []
    # Undo in the app: the notebook from before, saved whole.
    undo = {"bible": before, "revision": client.get(url).json()["revision"]}
    assert client.put(url, json=undo).status_code == 200
    assert found() == [(hall, "glossary")]
    change({"kind": "term", "op": "edit", "key": "guild hall", "target": "phòng hội"})
    assert found() == []


def test_a_change_after_the_whole_volume_is_checked_as_a_whole(
    app: tuple[TestClient, Settings, int],
) -> None:
    """Findings about the volume, not a line, are looked for only when every line is there."""
    client, settings, vid = app
    with open_db(settings.db_path) as conn:
        lines = [s for s in repo.list_segments(conn, volume_id=vid) if "*" not in s.source_text]
    _translate(settings, {s.id: s.source_text for s in lines})
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn, volume_id=vid, issues=[(None, "warning", "bible_suspect", "old finding")]
        )
    url = f"/api/v1/volumes/{vid}/bible"
    body = {
        "changes": [{"kind": "person", "op": "add", "name": "Rin"}],
        "revision": client.get(url).json()["revision"],
    }
    assert client.post(f"{url}/changes", json=body).status_code == 200
    issues = client.get(f"/api/v1/volumes/{vid}/issues").json()
    assert "old finding" not in [i["message"] for i in issues]
