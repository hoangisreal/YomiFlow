"""The notebook changed entry by entry through the route the app calls."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, GlossaryEntry
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import exports, notebook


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
    broken = Bible(
        series="S",
        characters=[Character(id="tom", name="Tom")],
        edges=[Edge(src="ghost", dst="tom", self_term="ta", other_term="ngươi")],
        glossary=[GlossaryEntry(source="Moon Gate", target="Cổng Trăng")],
    )
    with open_db(settings.db_path) as conn, transaction(conn):
        series = repo.get_volume(conn, vid).series_id
        save_bible(conn, series, broken)
    url = f"/api/v1/volumes/{vid}/bible"
    before = client.get(url).json()["bible"]
    body = {
        "changes": [{"kind": "term", "op": "delete", "key": "Moon Gate"}],
        "revision": client.get(url).json()["revision"],
    }
    deleted = client.post(f"{url}/changes", json=body)
    assert deleted.status_code == 200
    with open_db(settings.db_path) as conn:
        assert load_bible(conn, series).glossary == []
    undo = {"bible": before, "revision": deleted.json()["revision"]}
    assert client.put(url, json=undo).status_code == 200
    assert client.get(url).json()["bible"] == before
    # A fault of its own is still refused.
    before["characters"] *= 2
    undo["revision"] = client.get(url).json()["revision"]
    assert client.put(url, json=undo).json()["code"] == "bible_invalid"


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
    change({"kind": "term", "op": "delete", "key": "guild hall"})
    assert found() == []
    change(term)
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


def test_settling_a_pair_before_the_volume_is_translated_lists_no_line_as_missing(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, _settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    people = [{"kind": "person", "op": "add", "name": n} for n in ("Rin", "Tom")]
    pair = {"kind": "pair", "op": "add", "src": "Rin", "dst": "Tom"}
    body: dict[str, Any] = {
        "changes": [*people, {**pair, "self_term": "em", "other_term": "anh"}],
        "revision": client.get(url).json()["revision"],
    }
    assert client.post(f"{url}/changes", json=body).status_code == 200
    review = client.get(f"{url}/address").json()
    words = {"key": review["rows"][0]["key"], "self_term": "em", "other_term": "anh"}
    settled = client.put(f"{url}/address/words", json={**words, "revision": review["revision"]})
    assert settled.status_code == 200
    assert client.get(f"/api/v1/volumes/{vid}/issues").json() == []


def test_a_failed_check_does_not_make_a_saved_change_look_refused(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = app
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0].id
    _translate(settings, {line: "Chương Một"})

    def locked(*_args: object, **_kw: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(notebook, "run_qa", locked)
    url = f"/api/v1/volumes/{vid}/bible"
    body = {
        "changes": [{"kind": "person", "op": "add", "name": "Rin"}],
        "revision": client.get(url).json()["revision"],
    }
    saved = client.post(f"{url}/changes", json=body)
    assert saved.status_code == 200
    assert client.get(url).json()["revision"] == saved.json()["revision"]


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


def test_a_partly_translated_volume_checked_before_drops_what_no_longer_holds(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0].id
    _translate(settings, {line: "Chương Một"})
    before = client.post(f"/api/v1/volumes/{vid}/qa").json()  # lists the lines still missing
    missing = [i["segment_id"] for i in before if i["code"] == "untranslated"]
    assert missing and line not in missing
    with open_db(settings.db_path) as conn, transaction(conn):
        rows = [(s, "error", "untranslated", "Chưa có bản dịch") for s in missing]
        repo.replace_qa_issues(
            conn, volume_id=vid, issues=[*rows, (None, "warning", "glossary_drift", "old finding")]
        )
    url = f"/api/v1/volumes/{vid}/bible"
    body = {
        "changes": [{"kind": "person", "op": "add", "name": "Rin"}],
        "revision": client.get(url).json()["revision"],
    }
    assert client.post(f"{url}/changes", json=body).status_code == 200
    after = client.get(f"/api/v1/volumes/{vid}/issues").json()
    assert "old finding" not in [i["message"] for i in after]
    assert [i["segment_id"] for i in after if i["code"] == "untranslated"] == missing


def test_deleting_the_faulty_entry_itself_can_be_undone(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    twice = [GlossaryEntry(source=s, aliases=["Z"], target="x") for s in ("Gate", "Tower")]
    with open_db(settings.db_path) as conn, transaction(conn):
        save_bible(conn, repo.get_volume(conn, vid).series_id, Bible(series="S", glossary=twice))
    url = f"/api/v1/volumes/{vid}/bible"
    seen = client.get(url).json()
    delete = {"kind": "term", "op": "delete", "key": "Tower"}
    body = {"changes": [delete], "revision": seen["revision"]}
    deleted = client.post(f"{url}/changes", json=body)
    undo = {"bible": seen["bible"], "revision": deleted.json()["revision"]}
    assert client.put(url, json=undo).status_code == 200
    assert client.get(url).json()["revision"] == seen["revision"]


def test_only_a_change_the_checks_read_runs_them(
    app: tuple[TestClient, Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a long volume they take seconds, and the reader waits for them."""
    client, settings, vid = app
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0].id
    _translate(settings, {line: "Chương Một"})
    runs: list[int] = []
    monkeypatch.setattr(notebook, "run_qa", lambda _conn, volume, **_kw: runs.append(volume))
    url = f"/api/v1/volumes/{vid}/bible"

    def change(change: dict[str, Any]) -> int:
        runs.clear()
        body = {"changes": [change], "revision": client.get(url).json()["revision"]}
        assert client.post(f"{url}/changes", json=body).status_code == 200
        return len(runs)

    person = {"kind": "person", "op": "edit", "key": "rin"}
    assert change({"kind": "person", "op": "add", "name": "Rin"}) == 1
    assert change({"kind": "style", "text": "Câu ngắn."}) == 0
    assert change({**person, "notes": "a", "descriptor": "b"}) == 0
    assert change({**person, "narrator_self": "tớ"}) == 1


def _store(settings: Settings, vid: int, bible: Bible) -> None:
    with open_db(settings.db_path) as conn, transaction(conn):
        save_bible(conn, repo.get_volume(conn, vid).series_id, bible)


def test_a_notebook_given_away_is_taken_over_entry_by_entry(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    rin = Character(id="rin", name="Rin", name_vi="Lâm", evidence=["QUOTE one"])
    tom = Character(id="tom", name="Tom")
    gate = GlossaryEntry(source="Moon Gate", target="Cổng Trăng", evidence=["QUOTE two"])
    pair = Edge(src="rin", dst="tom", self_term="tớ", other_term="cậu", trigger="QUOTE three")
    _store(
        settings,
        vid,
        Bible(series="An older name", characters=[rin, tom], edges=[pair], glossary=[gate]),
    )
    given = client.get(f"{url}/share")
    assert given.status_code == 200 and "QUOTE" not in given.text
    name = unquote(given.headers["content-disposition"].partition("UTF-8''")[2])
    assert name == "S - sổ tay.json" and given.json()["title"] == "S"

    # The same people under another id, another word for the gate, and nobody called Tom.
    mine = Character(id="lam", name="Rin", name_vi="Rin")
    _store(
        settings,
        vid,
        Bible(
            series="S",
            characters=[mine],
            glossary=[GlossaryEntry(source="Moon Gate", target="Nguyệt Môn")],
        ),
    )
    revision = client.get(url).json()["revision"]
    seen = client.post(f"{url}/share/preview", json={"text": given.text}).json()
    assert client.get(url).json()["revision"] == revision == seen["revision"]
    entries = seen["diff"]["entries"]
    assert [(e["label"], e["state"], e["needs"]) for e in entries] == [
        ("Rin", "differs", []),
        ("Tom", "new", []),
        ("Rin → Tom", "new", [entries[1]["key"]]),
        ("Moon Gate", "differs", []),
    ]
    ticked = [change for e in entries if e["label"] != "Rin" for change in e["changes"]]
    body = {"changes": ticked, "revision": seen["revision"]}
    assert client.post(f"{url}/changes", json=body).status_code == 200
    now = client.get(url).json()["bible"]
    assert [(c["name"], c["name_vi"]) for c in now["characters"]] == [("Rin", "Rin"), ("Tom", "")]
    (edge,) = now["edges"]
    assert (edge["src"], edge["self_term"], edge["other_term"]) == ("lam", "tớ", "cậu")
    assert now["glossary"][0]["target"] == "Cổng Trăng"
    again = client.post(f"{url}/share/preview", json={"text": given.text}).json()
    assert [e["label"] for e in again["diff"]["entries"]] == ["Rin"]


def test_only_a_shared_notebook_can_be_opened_as_one(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, _settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible/share/preview"
    for text, code in (
        ("hello", "share_not_notebook"),
        (client.get(f"/api/v1/volumes/{vid}/bible").text, "share_not_notebook"),
        ('{"yomiflow_notebook": 2, "people": 1}', "share_newer"),
        ('{"yomiflow_notebook": 1}' + " " * 2_000_000, "share_too_large"),
    ):
        refused = client.post(url, json={"text": text})
        assert (refused.status_code, refused.json()["code"]) == (422, code)
    gone = "/api/v1/volumes/999/bible/share"
    assert client.get(gone).status_code == 404
    assert client.post(f"{gone}/save").status_code == 404
    empty = {"text": '{"yomiflow_notebook": 1}'}
    assert client.post(f"{gone}/preview", json=empty).status_code == 404


def test_the_desktop_app_saves_the_file_into_downloads(
    app: tuple[TestClient, Settings, int], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, vid = app
    monkeypatch.setattr(exports, "downloads_dir", lambda: tmp_path / "Downloads")
    url = f"/api/v1/volumes/{vid}/bible/share"
    first, second = (Path(client.post(f"{url}/save").json()["path"]) for _ in range(2))
    assert first.parent == tmp_path / "Downloads" and first != second
    assert first.read_text(encoding="utf-8") == client.get(url).text


def test_a_shared_notebook_does_not_replace_the_whole_one(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, _settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    before = client.get(url).json()
    shared = json.loads(client.get(f"{url}/share").text)
    body = {"bible": {"series": "S", **shared}, "revision": before["revision"]}
    assert client.put(url, json=body).status_code == 422
    assert client.get(url).json() == before


def test_merge_or_split_preview_undo_and_conflicting_edges(
    app: tuple[TestClient, Settings, int],
) -> None:
    client, settings, vid = app
    url = f"/api/v1/volumes/{vid}/bible"
    with open_db(settings.db_path) as conn, transaction(conn):
        bible = Bible(
            series="S",
            characters=[
                Character(id="a", code="aa", name="Blue", aliases=["Azure"]),
                Character(id="b", code="bb", name="Sky"),
                Character(id="c", code="cc", name="Ash"),
            ],
            edges=[
                Edge(src="a", dst="c", self_term="anh", other_term="em", status="confirmed"),
                Edge(src="b", dst="c", self_term="tôi", other_term="cậu", status="pinned"),
            ],
            glossary=[GlossaryEntry(source="Azure", target="Xanh")],
        )
        save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
        s = repo.list_segments(conn, volume_id=vid)[2]
        repo.write_machine_translation(
            conn,
            segment_id=s.id,
            text="“Chào em.”",
            origin="llm",
            model="m",
            cache_key=None,
            notes="⟦3#1|aa>cc⟧",
        )
    old = client.get(url).json()
    body = {"source": "a", "target": "b", "mode": "merge", "revision": old["revision"]}
    preview = url + "/identity/preview"
    assert client.post(preview.replace(f"/{vid}/", "/999/"), json=body).status_code == 404
    assert client.post(preview, json=body | {"target": "a"}).status_code == 422
    result = client.post(preview, json=body).json()
    assert client.get(url).json() == old
    assert result["dialogue"] == 1 and result["terms"] == ["Azure"]
    assert result["conflicts"] and result["aliases"] == ["Blue", "Azure"]
    changed = Bible.model_validate(result["bible"])
    assert changed.character("aa") == changed.by_id("b")
    assert len(changed.edges) == 1 and changed.edges[0].status == "pinned"
    assert changed.proposals[0].self_term == "anh"
    saved = client.put(url, json={"revision": old["revision"], "bible": result["bible"]}).json()
    assert client.post(preview, json=body).status_code == 409
    assert (
        client.put(url, json={"revision": saved["revision"], "bible": old["bible"]}).status_code
        == 200
    )
    assert client.get(url).json()["bible"] == old["bible"]
    split = client.post(preview, json=body | {"mode": "split", "target": "Azure"}).json()
    separate = Bible.model_validate(split["bible"])
    assert separate.by_name("Azure") != separate.by_id("a")
    applied = client.put(url, json={"revision": old["revision"], "bible": split["bible"]})
    assert applied.status_code == 200
    assert client.get(url).json()["bible"] == split["bible"]
    back = client.put(url, json={"revision": applied.json()["revision"], "bible": old["bible"]})
    assert back.status_code == 200
    assert client.get(url).json()["bible"] == old["bible"]
    assert separate.character("aa") == separate.by_id("a") and separate.edges == bible.edges
    assert client.post(preview, json=body | {"mode": "split", "target": "Ash"}).status_code == 422
