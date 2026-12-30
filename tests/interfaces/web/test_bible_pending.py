"""The offer to retranslate after a notebook change is kept by the server (ADR-0004): it survives
leaving the page and restarting the app, until the job for them ends or it is dismissed."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.pipeline import make_translator
from support.yf_helpers import translator_responder

from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.library.reimport import reimport_volume

Ctx = tuple[TestClient, Settings, int]


@pytest.fixture
def ctx(tmp_path: Path) -> Ctx:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    _translate(settings, vid)
    return TestClient(base_url="http://localhost", app=create_app(settings)), settings, vid


def _translate(settings: Settings, vid: int) -> None:
    with open_db(settings.db_path) as conn:
        for seg in repo.list_segments(conn, volume_id=vid):
            repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text=seg.source_text,
                origin="llm",
                model="m",
                cache_key=None,
            )


def _view(client: TestClient, vid: int) -> dict[str, Any]:
    res = client.get(f"/api/v1/volumes/{vid}/bible")
    assert res.status_code == 200
    out: dict[str, Any] = res.json()
    return out


def _rename(client: TestClient, vid: int, **names: str) -> None:
    view = _view(client, vid)
    have = {c["id"]: c for c in view["bible"]["characters"]}
    for cid, name_vi in names.items():
        have[cid] = have.get(cid, {"id": cid, "name": cid.title()}) | {"name_vi": name_vi}
    body = {
        "bible": view["bible"] | {"characters": list(have.values())},
        "revision": view["revision"],
    }
    assert client.put(f"/api/v1/volumes/{vid}/bible", json=body).status_code == 200


def _fake_job(monkeypatch: pytest.MonkeyPatch, run: Any) -> None:
    class Engine:
        class runner:
            class provider:
                name = "deepseek"

        def retranslate_for_bible(self, volume_id: int, ids: set[str]) -> RunStats:
            run()
            return RunStats(scenes=1)

        def switch_route(self, *_a: object) -> None: ...

    monkeypatch.setattr(services.translation, "translator", lambda *_a, **_k: Engine())


def test_changes_add_up_and_survive_a_restart(ctx: Ctx) -> None:
    client, settings, vid = ctx
    assert _view(client, vid)["pending_characters"] == []
    _rename(client, vid, rin="Lâm")
    _rename(client, vid, mia="Mai")
    _rename(client, vid, rin="Linh")
    again = TestClient(base_url="http://localhost", app=create_app(settings))
    assert _view(again, vid)["pending_characters"] == ["mia", "rin"]


def test_a_finished_job_clears_only_what_it_redid(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = ctx
    _rename(client, vid, rin="Lâm", mia="Mai")

    def stopped() -> None:
        raise Cancelled("stop")

    _fake_job(monkeypatch, stopped)
    with pytest.raises(Cancelled):
        services.retranslate_for_bible(settings, vid, {"rin"})
    assert _view(client, vid)["pending_characters"] == ["mia", "rin"]

    # An edit made while the job runs is not what the job read: it stays on offer.
    _fake_job(monkeypatch, lambda: _rename(client, vid, mia="My"))
    services.retranslate_for_bible(settings, vid, {"rin", "mia"})
    assert _view(client, vid)["pending_characters"] == ["mia"]
    _fake_job(monkeypatch, lambda: None)
    services.retranslate_for_bible(settings, vid, {"mia"})
    assert _view(client, vid)["pending_characters"] == []


def test_a_dry_run_over_real_text_keeps_the_offer(ctx: Ctx) -> None:
    client, settings, vid = ctx
    _rename(client, vid, rin="Lâm")
    services.retranslate_for_bible(settings, vid, {"rin"})  # echo: the real text stays old
    assert _view(client, vid)["pending_characters"] == ["rin"]


def test_dismissing_drops_the_offer_until_the_next_change(ctx: Ctx) -> None:
    client, _settings, vid = ctx
    _rename(client, vid, rin="Lâm", mia="Mai")
    url = f"/api/v1/volumes/{vid}/bible/pending/dismiss"
    done = client.post(url, json={"characters": ["rin"]})
    assert done.status_code == 200 and done.json()["pending_characters"] == ["mia"]
    _rename(client, vid, rin="Linh")
    assert _view(client, vid)["pending_characters"] == ["mia", "rin"]
    missing = client.post(
        f"/api/v1/volumes/{vid + 99}/bible/pending/dismiss", json={"characters": ["rin"]}
    )
    assert missing.status_code == 404


def test_no_offer_without_text_older_than_the_change(ctx: Ctx, tmp_path: Path) -> None:
    client, settings, _vid = ctx
    other = build_epub(tmp_path / "n.epub", [Chapter("c1.xhtml", "One", "<p>Rin waved.</p>")])
    with open_db(settings.db_path) as conn:
        fresh = import_epub(conn, other, books_dir=settings.books_dir, series="Other")
    _rename(client, fresh, rin="Lâm")
    assert _view(client, fresh)["pending_characters"] == []  # nothing translated yet
    _translate(settings, fresh)
    assert _view(client, fresh)["pending_characters"] == []  # translated with the new name

    # A job at work read the notebook before the change: what it writes later is old too.
    with open_db(settings.db_path) as conn:
        repo.start_job(conn, volume_id=fresh, kind="translate")
    _rename(client, fresh, rin="Linh")
    assert _view(client, fresh)["pending_characters"] == ["rin"]


def test_a_reimport_keeps_the_offer(ctx: Ctx, tmp_path: Path) -> None:
    client, settings, vid = ctx
    _rename(client, vid, rin="Lâm")
    body = SCENE_BREAK_BODY + "<p>One more line.</p>"
    epub = build_epub(tmp_path / "b2.epub", [Chapter("c1.xhtml", "Chapter One", body)])
    with open_db(settings.db_path) as conn:
        report = reimport_volume(conn, vid, epub, books_dir=settings.books_dir)
    assert _view(client, report.volume_id)["pending_characters"] == ["rin"]


@pytest.mark.parametrize("kind", ["prescan", "pipeline", "sample", "series-queue"])
def test_an_edit_while_reading_ahead_is_not_offered(ctx: Ctx, tmp_path: Path, kind: str) -> None:
    """Those jobs read the notebook only after Phase 1, so what they write has the edit: the
    offer would sell a retranslation of a volume that is already right."""
    client, settings, _vid = ctx
    other = build_epub(tmp_path / "n.epub", [Chapter("c1.xhtml", "One", "<p>Rin waved.</p>")])
    with open_db(settings.db_path) as conn:
        fresh = import_epub(conn, other, books_dir=settings.books_dir, series="Other")
        repo.start_job(conn, volume_id=fresh, kind=kind)
    _rename(client, fresh, rin="Lâm")
    with open_db(settings.db_path) as conn:
        repo.add_event(conn, volume_id=fresh, kind="prescan.done", payload={})
    _translate(settings, fresh)
    assert _view(client, fresh)["pending_characters"] == []
    if kind != "prescan":  # past Phase 1 the job may hold the old notebook
        _rename(client, fresh, rin="Linh")
        _translate(settings, fresh)
        assert _view(client, fresh)["pending_characters"] == ["rin"]


def test_a_deleted_character_is_not_offered(ctx: Ctx) -> None:
    client, _settings, vid = ctx
    _rename(client, vid, rin="Lâm", mia="Mai")
    view = _view(client, vid)
    kept = [c for c in view["bible"]["characters"] if c["id"] != "rin"]
    body = {"bible": view["bible"] | {"characters": kept}, "revision": view["revision"]}
    assert client.put(f"/api/v1/volumes/{vid}/bible", json=body).status_code == 200
    # Its id matches no scene any more: a job for it would redo nothing.
    assert _view(client, vid)["pending_characters"] == ["mia"]


FIRST_PERSON = [
    Chapter("c1.xhtml", "One", "<p>I closed the door.</p><p>The street was empty.</p>"),
    Chapter("c2.xhtml", "Two", "<p>I went home.</p>"),
    Chapter("c3.xhtml", "Three", "<p>The rain fell.</p>"),
]


@pytest.mark.parametrize("reimported", [False, True])
def test_chapters_that_lost_their_narrator_are_redone(
    ctx: Ctx, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reimported: bool
) -> None:
    """The narrator says "I" and is named nowhere: only the old notebook knows these scenes."""
    client, settings, _vid = ctx
    epub = build_epub(tmp_path / "i.epub", FIRST_PERSON)
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="First Person")
    _rename(client, vid, rin="Lâm")

    def put(pov: list[dict[str, Any]]) -> None:
        view = _view(client, vid)
        body = {"bible": view["bible"] | {"pov": pov}, "revision": view["revision"]}
        assert client.put(f"/api/v1/volumes/{vid}/bible", json=body).status_code == 200

    told = [
        {"volume": v, "chapter": c, "scene": 0, "character": "rin"}
        for v, c in ((1, 1), (1, 2), (2, 3))
    ]
    put(told)
    _translate(settings, vid)
    put(told[1:])  # chapter 1 has no narrator any more; volume 2 is another book
    put(told[1:2])
    assert _view(client, vid)["pending_characters"] == ["rin"]
    if reimported:
        more = [*FIRST_PERSON, Chapter("c4.xhtml", "Four", "<p>The end.</p>")]
        again = build_epub(tmp_path / "i2.epub", more)
        with open_db(settings.db_path) as conn:
            vid = reimport_volume(conn, vid, again, books_dir=settings.books_dir).volume_id

    mock = MockProvider(responder=translator_responder)
    monkeypatch.setattr(
        services.translation,
        "translator",
        lambda *_a, **_k: make_translator(settings.db_path, mock),
    )
    services.retranslate_for_bible(settings, vid, {"rin"})
    with open_db(settings.db_path) as conn:
        new = {
            ch.ordinal
            for ch in repo.list_chapters(conn, vid)
            for s in repo.list_segments(conn, chapter_id=ch.id)
            if (tr := repo.get_translations(conn, [s.id]).get(s.id)) and tr.text.startswith("VI·")
        }
    assert new == {1, 2}  # 2: rin still tells it
    assert _view(client, vid)["pending_characters"] == []
    # Redone: another change of rin does not bring chapter 1 back.
    _rename(client, vid, rin="Linh")
    assert services.retranslate_for_bible(settings, vid, {"rin"}).scenes == 1
