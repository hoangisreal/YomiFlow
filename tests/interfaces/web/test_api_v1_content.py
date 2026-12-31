"""/api/v1 bible, segments, QA and export (ADR-0011)."""

import contextlib
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, GlossaryEntry
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

Ctx = tuple[TestClient, Settings, int]


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    return TestClient(base_url="http://localhost", app=create_app(settings)), settings, vid


def _character(cid: str) -> dict[str, object]:
    return {"id": cid, "name": cid.title()}


def test_bible_replace_refuses_a_stale_revision(ctx: Ctx) -> None:
    client, _settings, vid = ctx
    url = f"/api/v1/volumes/{vid}/bible"
    view = client.get(url).json()
    assert view["approved"] is False and view["bible"]["characters"] == []
    bible = view["bible"] | {"characters": [_character("rin")]}
    saved = client.put(url, json={"bible": bible, "revision": view["revision"]})
    assert saved.status_code == 200
    assert saved.json()["changed_characters"] == ["rin"]
    after = client.get(url).json()
    assert after["revision"] == saved.json()["revision"] != view["revision"]
    assert after["bible"]["characters"][0]["code"]  # codes are assigned on save
    # A second window still holding the first revision must not wipe "rin" out.
    stale = client.put(url, json={"bible": view["bible"], "revision": view["revision"]})
    assert stale.status_code == 409
    assert [c["id"] for c in client.get(url).json()["bible"]["characters"]] == ["rin"]
    assert client.put(url, json={"bible": {"series": "S"}}).status_code == 422
    assert client.get(f"/api/v1/volumes/{vid + 99}/bible").status_code == 404


def test_a_merge_right_after_a_save_is_not_handed_out(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Phase 1 merge waiting on the write lock commits the moment the PUT releases it; the
    revision returned must be the PUT's own, so the client's next PUT is refused (409)."""
    client, settings, vid = ctx
    url = f"/api/v1/volumes/{vid}/bible"
    view = client.get(url).json()
    real = transaction

    @contextlib.contextmanager
    def then_phase1_merges(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
        with real(conn) as c:
            yield c
        # One merge, after the save: the checks that follow it have a transaction of their own.
        monkeypatch.setattr(services.notebook, "transaction", real)
        with open_db(settings.db_path) as other, real(other):
            series = repo.get_volume(other, vid).series_id
            merged = load_bible(other, series)
            merged.characters.append(Character(id="phase1", name="Phase One"))
            save_bible(other, series, merged)

    monkeypatch.setattr(services.notebook, "transaction", then_phase1_merges)
    bible = view["bible"] | {"characters": [_character("rin")]}
    saved = client.put(url, json={"bible": bible, "revision": view["revision"]}).json()
    assert saved["changed_characters"] == ["rin"]  # the merge is not the client's change
    again = client.put(url, json={"bible": bible, "revision": saved["revision"]})
    assert again.status_code == 409  # the merged "phase1" character is not overwritten
    ids = [c["id"] for c in client.get(url).json()["bible"]["characters"]]
    assert ids == ["rin", "phase1"]


@pytest.mark.parametrize(
    ("characters", "edges"),
    [
        ([_character("rin"), _character("rin")], []),
        (
            [_character("rin")],
            [{"src": "rin", "dst": "ghost", "self_term": "tớ", "other_term": "cậu"}],
        ),
        ([_character("rin") | {"code": "ab"}, _character("mia") | {"code": "AB"}], []),
    ],
)
def test_a_broken_bible_is_refused(
    ctx: Ctx, characters: list[dict[str, object]], edges: list[dict[str, object]]
) -> None:
    client, _settings, vid = ctx
    url = f"/api/v1/volumes/{vid}/bible"
    view = client.get(url).json()
    bible = view["bible"] | {"characters": characters, "edges": edges}
    refused = client.put(url, json={"bible": bible, "revision": view["revision"]})
    assert refused.status_code == 422
    assert client.get(url).json()["revision"] == view["revision"]


def test_bible_approve(ctx: Ctx) -> None:
    client, settings, vid = ctx
    approved = client.post(f"/api/v1/volumes/{vid}/bible/approve")
    assert approved.status_code == 200 and approved.json()["approved"] is True
    assert client.post(f"/api/v1/volumes/{vid + 99}/bible/approve").status_code == 404
    with open_db(settings.db_path) as conn:
        repo.archive_volume(conn, vid)
    assert client.post(f"/api/v1/volumes/{vid}/bible/approve").status_code == 409


def test_segments_list_and_chapter_scope(ctx: Ctx, tmp_path: Path) -> None:
    client, settings, vid = ctx
    rows = client.get(f"/api/v1/volumes/{vid}/segments").json()
    assert rows and all(r["translation"] is None and r["issues"] == [] for r in rows)
    chapter = rows[0]["segment"]["chapter_id"]
    scoped = client.get(f"/api/v1/volumes/{vid}/segments", params={"chapter": chapter}).json()
    assert {r["segment"]["chapter_id"] for r in scoped} == {chapter}
    other_epub = build_epub(tmp_path / "o.epub", [Chapter("c1.xhtml", "Other", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        other = import_epub(conn, other_epub, books_dir=settings.books_dir, series="Other")
        other_chapter = repo.list_chapters(conn, other)[0].id
    # A chapter of another volume is not part of this one.
    bad = client.get(f"/api/v1/volumes/{vid}/segments", params={"chapter": other_chapter})
    assert bad.status_code == 404
    assert client.get(f"/api/v1/volumes/{vid + 99}/segments").status_code == 404


@pytest.mark.parametrize(
    ("text", "code", "tags"),
    [
        ("Cậu nghiêm túc đấy à<t2/>?", "tags_missing", "<t1>…</t1>"),
        ("Cậu nghiêm túc đấy à?", "tags_missing", "<t1>…</t1>, <t2/>"),
        ("Cậu <t1>nghiêm túc đấy à?<t2/>", "tags_wrong", "<t1>…</t1>, <t2/>"),  # t2 inside t1
        ("Cậu <t9>nghiêm túc</t9> đấy à<t2/>?", "tags_wrong", "<t1>…</t1>, <t9>"),
    ],
)
def test_a_hand_edit_breaking_a_tag_says_which_in_the_apps_language(
    tmp_path: Path, text: str, code: str, tags: str
) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    body = "<p>Are you <i>serious</i><br/>?</p>"
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", body)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    rows = client.get(f"/api/v1/volumes/{vid}/segments").json()
    sid = next(r["segment"]["id"] for r in rows if "<t1>" in r["segment"]["source_text"])
    refused = client.put(f"/api/v1/segments/{sid}", json={"text": text})
    empty = client.put(f"/api/v1/segments/{sid}", json={"text": " "})
    assert refused.status_code == 422
    reply = refused.json()
    assert reply["code"] == code and reply["params"] == {"tags": tags}
    # The fallback for a client without the code is Vietnamese too, not the engine's own log line.
    assert tags in reply["detail"] and "missing" not in reply["detail"]
    assert empty.status_code == 422 and empty.json()["code"] == "translation_empty"


def test_hand_edit_locks_and_survives_a_run(ctx: Ctx) -> None:
    client, settings, vid = ctx
    services.translate(settings, vid)
    sid = client.get(f"/api/v1/volumes/{vid}/segments").json()[0]["segment"]["id"]
    assert client.put(f"/api/v1/segments/{sid}", json={"text": "   "}).status_code == 422
    edited = client.put(f"/api/v1/segments/{sid}", json={"text": " Hội quán thơm mùi bánh. "})
    assert edited.status_code == 200
    tr = edited.json()["translation"]
    assert tr["text"] == "Hội quán thơm mùi bánh." and tr["human_locked"] is True
    services.translate(settings, vid)  # a machine run must not overwrite the hand edit
    with open_db(settings.db_path) as conn:
        assert repo.get_translations(conn, [sid])[sid].text == "Hội quán thơm mùi bánh."
    unlocked = client.post(f"/api/v1/segments/{sid}/unlock").json()
    assert unlocked["translation"]["human_locked"] is False
    assert client.put("/api/v1/segments/999999", json={"text": "x"}).status_code == 404
    assert client.post("/api/v1/segments/999999/unlock").status_code == 404


def test_attempt_history_and_restore(ctx: Ctx) -> None:
    client, settings, vid = ctx
    services.translate(settings, vid)
    sid = client.get(f"/api/v1/volumes/{vid}/segments").json()[0]["segment"]["id"]
    client.put(f"/api/v1/segments/{sid}", json={"text": "Bản sửa tay."})
    attempts = client.get(f"/api/v1/segments/{sid}/attempts").json()
    machine = next(a for a in attempts if a["text"] != "Bản sửa tay.")
    restored = client.post(f"/api/v1/segments/{sid}/attempts/{machine['id']}/restore").json()
    assert restored["translation"]["text"] == machine["text"]
    assert restored["translation"]["human_locked"] is True  # a restore is a choice of yours
    assert client.post(f"/api/v1/segments/{sid}/attempts/999999/restore").status_code == 404
    assert client.get("/api/v1/segments/999999/attempts").status_code == 404
    with open_db(settings.db_path) as conn:
        repo.archive_volume(conn, vid)
    archived = client.put(f"/api/v1/segments/{sid}", json={"text": "Muộn rồi."})
    assert archived.status_code == 409
    # Unlocking would drop the series override the replacement volume relies on.
    assert client.post(f"/api/v1/segments/{sid}/unlock").status_code == 409
    with open_db(settings.db_path) as conn:
        assert repo.get_translations(conn, [sid])[sid].human_locked


def test_keeping_a_phrase_teaches_the_notebook_and_clears_its_issues(ctx: Ctx) -> None:
    client, settings, vid = ctx
    services.translate(settings, vid)  # echo: every line comes back in English
    issues = client.post(f"/api/v1/volumes/{vid}/qa").json()
    river = next(i for i in issues if i["code"] == "echo" and _line(settings, i) == RIVER)
    kept = client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": f"  {RIVER} "})
    assert kept.status_code == 200 and kept.json()["added"] is True
    open_now = kept.json()["issues"]
    assert all(i["segment_id"] != river["segment_id"] or i["code"] != "echo" for i in open_now)
    # Kept whole: the other echoed lines (sharing "the") are still flagged.
    assert any(i["code"] == "echo" for i in open_now)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
    entry = next(g for g in bible.glossary if g.source == RIVER)
    assert (entry.target, entry.category, entry.status) == (RIVER, "keep", "confirmed")
    again = client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": RIVER.upper()})
    assert again.json()["added"] is False  # no duplicate entry
    assert client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": " "}).status_code == 422
    # A bare English word would hide every leftover: refused.
    assert client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": "The"}).status_code == 422
    assert client.post(f"/api/v1/volumes/{vid + 99}/keep", json={"phrase": "x"}).status_code == 404


def test_keeping_one_name_of_a_term_leaves_its_other_name_translated(ctx: Ctx) -> None:
    client, settings, vid = ctx
    council = GlossaryEntry(
        source="Student Council", aliases=["生徒会"], target="Hội học sinh", status="confirmed"
    )
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, vid).series_id
        save_bible(conn, series, Bible(series="S", glossary=[council]))
        conn.commit()
    kept = client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": "生徒会"})
    assert kept.json()["added"] is True
    with open_db(settings.db_path) as conn:
        terms = {tuple(g.names()): g.target for g in load_bible(conn, series).glossary}
    assert terms == {("Student Council",): "Hội học sinh", ("生徒会",): "生徒会"}


RIVER = "Night fell over the river."


def test_a_style_check_can_be_switched_off_for_the_series(ctx: Ctx) -> None:
    client, settings, vid = ctx
    epub2 = build_epub(
        settings.data_dir / "b2.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)]
    )
    with open_db(settings.db_path) as conn:
        vid2 = import_epub(
            conn, epub2, books_dir=settings.books_dir, series="Fixture", volume=2, force=True
        )
        sid = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, sid)  # a confirmed term the echoed lines lack
        bible.glossary.append(GlossaryEntry(source="morning", target="sáng", status="confirmed"))
        save_bible(conn, sid, bible)

    def glossary(v: int) -> list[int]:
        rows = client.get(f"/api/v1/volumes/{v}/issues").json()
        return [int(i["id"]) for i in rows if i["code"] == "glossary"]

    for v in (vid, vid2):
        services.translate(settings, v)  # echo: every line comes back in English
        client.post(f"/api/v1/volumes/{v}/qa")
    assert len(glossary(vid)) >= 2 and glossary(vid2)
    dismissed = glossary(vid)[0]
    assert client.post(f"/api/v1/issues/{dismissed}/resolve").status_code == 200
    rules = client.get(f"/api/v1/volumes/{vid}/qa-rules").json()
    assert {"code": "glossary", "on": True} in rules
    codes = {r["code"] for r in rules}
    assert not codes & {"placeholder", "untranslated", "echo"}  # integrity checks stay on

    off = client.put(f"/api/v1/volumes/{vid}/qa-rules/glossary", json={"on": False})
    assert off.status_code == 200 and {"code": "glossary", "on": False} in off.json()
    # Re-checked at once, in every volume of the series (findings there drive paid steps).
    assert glossary(vid) == [] and glossary(vid2) == []
    assert all(i["code"] != "glossary" for i in client.post(f"/api/v1/volumes/{vid}/qa").json())
    # Switched on again: the findings come back, but a dismissed one stays dismissed.
    client.put(f"/api/v1/volumes/{vid2}/qa-rules/glossary", json={"on": True})
    assert glossary(vid) and glossary(vid2)
    with open_db(settings.db_path) as conn:
        gone = repo.get_qa_issue(conn, dismissed).segment_id
    back = client.get(f"/api/v1/volumes/{vid}/issues").json()
    assert gone not in [i["segment_id"] for i in back if i["code"] == "glossary"]

    put = client.put(f"/api/v1/volumes/{vid}/qa-rules/echo", json={"on": False})
    assert put.status_code == 422
    assert client.get(f"/api/v1/volumes/{vid + 99}/qa-rules").status_code == 404
    missing = client.put(f"/api/v1/volumes/{vid + 99}/qa-rules/glossary", json={"on": False})
    assert missing.status_code == 404


def test_keeping_a_phrase_the_notebook_translates_turns_that_term_into_a_kept_one(ctx: Ctx) -> None:
    client, settings, vid = ctx
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, sid)
        bible.glossary.append(GlossaryEntry(source="Starlight Club", target="CLB Ánh Sao"))
        save_bible(conn, sid, bible)
    kept = client.post(f"/api/v1/volumes/{vid}/keep", json={"phrase": "starlight club"})
    assert kept.status_code == 200 and kept.json()["added"] is True
    with open_db(settings.db_path) as conn:
        found = [g for g in load_bible(conn, sid).glossary if g.source == "Starlight Club"]
    assert [(g.target, g.category, g.status) for g in found] == [
        ("Starlight Club", "keep", "confirmed")
    ]


def _line(settings: Settings, issue: dict[str, object]) -> str:
    with open_db(settings.db_path) as conn:
        return repo.get_segment(conn, int(str(issue["segment_id"]))).plain_text


def test_issues_rerun_and_resolve(ctx: Ctx) -> None:
    client, settings, vid = ctx
    services.translate(settings, vid)
    sid = client.get(f"/api/v1/volumes/{vid}/segments").json()[0]["segment"]["id"]
    with open_db(settings.db_path) as conn:
        source = repo.get_segment(conn, sid).source_text
    # Text identical to the English source is flagged as untranslated by the offline checks.
    client.put(f"/api/v1/segments/{sid}", json={"text": source})
    issues = client.post(f"/api/v1/volumes/{vid}/qa").json()
    assert issues == client.get(f"/api/v1/volumes/{vid}/issues").json()
    assert issues, "the copied-source segment should raise at least one issue"
    first = issues[0]
    resolved = client.post(f"/api/v1/issues/{first['id']}/resolve")
    assert resolved.status_code == 200 and resolved.json()["resolved"] is True
    open_ids = [i["id"] for i in client.get(f"/api/v1/volumes/{vid}/issues").json()]
    assert first["id"] not in open_ids
    every = client.get(f"/api/v1/volumes/{vid}/issues", params={"include_resolved": True})
    assert first["id"] in [i["id"] for i in every.json()]
    assert client.post("/api/v1/issues/999999/resolve").status_code == 404
    assert client.get(f"/api/v1/volumes/{vid + 99}/issues").status_code == 404
    assert client.post(f"/api/v1/volumes/{vid + 99}/qa").status_code == 404


def test_export_and_download(ctx: Ctx, tmp_path: Path) -> None:
    client, settings, vid = ctx
    url = f"/api/v1/volumes/{vid}/export"
    assert client.get(url).json() == {
        "report": None,
        "downloadable": False,
        "file_name": "Fixture - T01 (vi).epub",
        "file_name_bilingual": "Fixture - T01 (vi) (song ngữ).epub",
    }
    assert client.get(f"{url}/file").status_code == 404
    services.translate(settings, vid)
    assert client.post(url).status_code == 200  # the body is optional
    done = client.post(url, json={"title": "Tựa Việt"})
    assert done.status_code == 200
    view = done.json()
    # The test settings translate with the echo double: its lines are reported apart.
    assert view["downloadable"] is True and view["report"]["dry_run"] > 0
    file = client.get(f"{url}/file")
    assert file.status_code == 200 and file.headers["content-type"] == "application/epub+zip"
    # A CLI export with -o outside the library is reported but never served.
    services.export(settings, vid, tmp_path / "elsewhere.epub")
    assert client.get(url).json()["downloadable"] is False
    assert client.get(f"{url}/file").status_code == 404
    assert client.post(f"/api/v1/volumes/{vid + 99}/export", json={}).status_code == 404


def test_save_export_copies_into_downloads_without_overwriting(
    ctx: Ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The desktop shell cannot rely on WebView blob downloads; the sidecar copies the file
    into the OS Downloads folder it picks itself (the client never names a destination)."""
    client, settings, vid = ctx
    downloads = tmp_path / "Downloads"
    monkeypatch.setattr(services.exports, "downloads_dir", lambda: downloads)
    url = f"/api/v1/volumes/{vid}/export/save"
    assert client.post(url).status_code == 404  # nothing exported yet
    services.translate(settings, vid)
    assert client.post(f"/api/v1/volumes/{vid}/export").status_code == 200
    first = client.post(url, json={"path": "/etc/evil.epub"})  # unknown fields are ignored
    assert first.status_code == 200
    saved = Path(first.json()["path"])
    assert saved.parent == downloads and saved.suffix == ".epub"
    _view, source = services.last_export(settings, vid)
    assert source is not None and saved.read_bytes() == source.read_bytes()
    second = Path(client.post(url).json()["path"])
    assert second != saved and second.name == f"{saved.stem} (1).epub"
    assert saved.read_bytes() == source.read_bytes()  # the first copy is untouched
    # A CLI export outside the library is not served, so not copied either.
    services.export(settings, vid, tmp_path / "elsewhere.epub")
    assert client.post(url).status_code == 404
    assert client.post(f"/api/v1/volumes/{vid + 99}/export/save").status_code == 404


def test_save_export_reports_a_disk_error_and_leaves_no_partial_file(
    ctx: Ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = ctx
    services.translate(settings, vid)
    assert client.post(f"/api/v1/volumes/{vid}/export").status_code == 200
    url = f"/api/v1/volumes/{vid}/export/save"
    blocked = tmp_path / "not-a-folder"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setattr(services.exports, "downloads_dir", lambda: blocked)
    r = client.post(url)  # e.g. macOS refused Downloads access: a reason, not a bare 500
    assert r.status_code == 409 and "not-a-folder" in r.json()["detail"]

    downloads = tmp_path / "Downloads"
    monkeypatch.setattr(services.exports, "downloads_dir", lambda: downloads)

    def disk_full(fh: object, data: bytes) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(services.exports, "_write_all", disk_full)
    assert client.post(url).status_code == 409
    assert list(downloads.iterdir()) == []  # no truncated EPUB under the real name


def test_address_style_switch_rederives_ruled_pairs(ctx: Ctx) -> None:
    from yomiflow.content.bible.model import Edge
    from yomiflow.content.bible.xungho import Relation

    client, settings, vid = ctx
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, series_id)
        bible.characters = [
            Character(id="mr", name="Mr B", gender="male"),
            Character(id="mrs", name="Mrs B", gender="female"),
        ]
        bible.edges = [
            Edge(
                src="mr",
                dst="mrs",
                self_term="anh",
                other_term="em",
                relation=Relation(bond="lovers", age="older"),
                terms_from="rule:lovers_m",
                suggested=("tôi", "bà"),
            )
        ]
        with transaction(conn):
            save_bible(conn, series_id, bible)
    url = f"/api/v1/volumes/{vid}/bible/style"
    revision = client.get(f"/api/v1/volumes/{vid}/bible").json()["revision"]
    done = client.put(url, json={"address_style": "classic", "revision": revision})
    assert done.status_code == 200, done.text
    body = done.json()
    assert body["address_style"] == "classic" and body["changed_edges"] == 1
    assert body["changed_characters"] == ["mr", "mrs"]  # both ends: their scenes need redoing
    edge = client.get(f"/api/v1/volumes/{vid}/bible").json()["bible"]["edges"][0]
    assert (edge["self_term"], edge["other_term"]) == ("tôi", "bà")
    stale = client.put(url, json={"address_style": "modern", "revision": revision})
    assert stale.status_code == 409
    back = client.put(url, json={"address_style": "modern", "revision": body["revision"]})
    assert back.status_code == 200 and back.json()["changed_edges"] == 1
    bad = client.put(url, json={"address_style": "medieval", "revision": revision})
    assert bad.status_code == 422
    missing = f"/api/v1/volumes/{vid + 99}/bible/style"
    assert client.put(missing, json={"address_style": "modern", "revision": "x"}).status_code == 404


def test_stale_segments_block_the_app_export(ctx: Ctx) -> None:
    """A failed re-translation keeps the old text flagged stale: the app must not ship it
    silently, but the user can still choose to (allow_stale), and the report counts them."""
    client, settings, vid = ctx
    url = f"/api/v1/volumes/{vid}/export"
    services.translate(settings, vid)
    with open_db(settings.db_path) as conn:
        first = repo.list_segments(conn, volume_id=vid)[0].id
        with transaction(conn):
            # A real line: the echo double's lines are reported as dry_run, never shipped.
            conn.execute("UPDATE translation SET model = 'mock' WHERE segment_id = ?", (first,))
            repo.flag_stale(conn, segment_ids=[first])
    refused = client.post(url, json={})
    assert refused.status_code == 409 and "1" in refused.json()["detail"]
    assert client.get(url).json()["report"] is None  # nothing was written
    done = client.post(url, json={"allow_stale": True})
    assert done.status_code == 200 and done.json()["report"]["stale"] == 1
    # The CLI path keeps exporting (scripts rely on it) and reports the count.
    assert services.export(settings, vid).stale == 1


def test_replacement_rules_crud_preview_and_apply(ctx: Ctx) -> None:
    client, settings, vid = ctx
    base = f"/api/v1/volumes/{vid}/rules"
    with open_db(settings.db_path) as conn:
        seg, locked = repo.list_segments(conn, volume_id=vid)[:2]
        repo.write_machine_translation(
            conn, segment_id=seg.id, text="Chào Senpai.", origin="llm", model="m", cache_key="k"
        )
        repo.set_human_translation(conn, segment_id=locked.id, text="Chào Senpai.")

    series = client.post(base, json={"pattern": "Senpai", "replacement": "tiền bối"})
    assert series.status_code == 201 and series.json()["series_id"] is not None
    glob = client.post(base + "?scope=global", json={"pattern": "Chào", "replacement": "Chào"})
    assert glob.status_code == 201 and glob.json()["series_id"] is None
    listed = client.get(base).json()["rules"]
    assert [r["id"] for r in listed] == [glob.json()["id"], series.json()["id"]]
    assert client.post(base, json={"pattern": "(", "is_regex": True}).status_code == 422

    preview = client.post(base + "/apply").json()
    assert preview["written"] is False
    assert [c["segment_id"] for c in preview["changes"]] == [seg.id]  # the hand edit is left out
    applied = client.post(base + "/apply?write=true").json()
    assert applied["written"] is True and applied["changes"][0]["after"] == "Chào tiền bối."
    with open_db(settings.db_path) as conn:
        trs = repo.get_translations(conn, [seg.id, locked.id])
    assert trs[seg.id].text == "Chào tiền bối." and not trs[seg.id].human_locked
    assert trs[locked.id].text == "Chào Senpai."

    rid = series.json()["id"]
    edited = client.put(f"/api/v1/rules/{rid}", json={"pattern": "Senpai", "enabled": False})
    assert edited.status_code == 200 and edited.json()["enabled"] is False
    assert client.delete(f"/api/v1/rules/{rid}").status_code == 204
    assert client.delete(f"/api/v1/rules/{rid}").status_code == 404
    assert client.put(f"/api/v1/rules/{rid}", json={"pattern": "x"}).status_code == 404
    assert client.get(f"/api/v1/volumes/{vid + 99}/rules").status_code == 404
    assert (
        client.post(f"/api/v1/volumes/{vid + 99}/rules", json={"pattern": "a"}).status_code == 404
    )
    assert client.post(f"/api/v1/volumes/{vid + 99}/rules/apply").status_code == 404


def test_whole_book_search_source_and_target(ctx: Ctx) -> None:
    client, _, vid = ctx
    url = f"/api/v1/volumes/{vid}/segments"
    lines = client.get(url, params={"q": "GUILD hall"}).json()
    assert len(lines) == 1
    sid = lines[0]["segment"]["id"]
    assert client.put(f"/api/v1/segments/{sid}", json={"text": "Một mái nhà."}).status_code == 200
    assert client.get(url, params={"q": "MÁI"}).json()[0]["segment"]["id"] == sid
    assert client.get(url, params={"q": "%_"}).json() == []
    assert client.get("/api/v1/volumes/99999/segments?q=word").status_code == 404


def test_suspect_pair_links_to_actual_edge_without_declaring_every_line_wrong(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    book = build_epub(
        tmp_path / "dialogue.epub", [Chapter("a.xhtml", "One", "<p>“You are late.”</p>" * 6)]
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, book, books_dir=settings.books_dir, series="S")
        bible = Bible.model_validate(
            {
                "series": "S",
                "characters": [
                    {"id": "a", "name": "Lan", "code": "la"},
                    {"id": "b", "name": "Min", "code": "mi"},
                ],
                "edges": [
                    {
                        "src": "a",
                        "dst": "b",
                        "self_term": "tôi",
                        "other_term": "cậu",
                        "status": "confirmed",
                    }
                ],
            }
        )
        with transaction(conn):
            save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
            for i, s in enumerate(repo.list_segments(conn, volume_id=vid)):
                repo.write_machine_translation(
                    conn,
                    segment_id=s.id,
                    text="“Mày đến muộn rồi.”" if i < 5 else "“Cậu đến muộn rồi.”",
                    origin="llm",
                    model="m",
                    cache_key=None,
                    notes=f"⟦{s.ordinal}#1|la>mi⟧",
                )
    services.rerun_qa(settings, vid)
    client = TestClient(create_app(settings), base_url="http://localhost")
    base = f"/api/v1/volumes/{vid}"
    items = client.get(base + "/issues/page?code=bible_suspect").json()["items"]
    row = items[0]["address"][0]
    assert row["related"] == 6 and row["flagged"] == 5 and "Mày" in row["example"]
    assert row["key"] == client.get(base + "/bible/address").json()["rows"][0]["key"]
    assert client.get(base + "/bible").json()["bible"]["edges"][0]["status"] == "confirmed"


def test_search_matches_the_visible_line_not_its_tags(ctx: Ctx) -> None:
    client, settings, vid = ctx
    with open_db(settings.db_path) as conn:
        seg = next(s for s in repo.list_segments(conn, volume_id=vid) if "<t1>" in s.source_text)
        repo.set_human_translation(conn, segment_id=seg.id, text="<t1>Đêm</t1> buông.")
    url = f"/api/v1/volumes/{vid}/segments"
    assert client.get(url, params={"q": "đêm buông"}).json()[0]["segment"]["id"] == seg.id
    assert not client.get(url, params={"q": "t1"}).json()
