"""API v1: rearranging the shelf (ADR-0028)."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    made = Settings(data_dir=tmp_path / "data").all_on("echo")
    made.ensure_dirs()
    for name, number in (("S", 1), ("S", 2), ("T", 1)):
        body = f"<h1>One</h1><p>Line of {name} {number}.</p>"
        epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "One", body)], title=name)
        services.import_book(made, epub, series=name, volume=number)
    return made


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(base_url="http://localhost", app=create_app(settings))


def _cards(client: TestClient) -> dict[tuple[str, int], dict[str, int]]:
    return {(v["series_name"], v["ordinal"]): v for v in client.get("/api/v1/volumes").json()}


def test_move_and_undo(client: TestClient) -> None:
    cards = _cards(client)
    vid, series = cards["S", 2]["id"], cards["T", 1]["series_id"]
    place = {"volume_id": vid, "series_id": series, "ordinal": 2}
    done = client.post("/api/v1/volumes/arrange", json={"volumes": [place]})
    assert done.status_code == 200 and done.json()["series_id"] == series
    assert set(_cards(client)) == {("S", 1), ("T", 1), ("T", 2)}
    undo = client.post("/api/v1/volumes/arrange", json={"volumes": done.json()["before"]})
    assert undo.status_code == 200 and set(_cards(client)) == set(cards)


def test_bad_requests(client: TestClient) -> None:
    cards = _cards(client)
    vid, series = cards["S", 2]["id"], cards["S", 2]["series_id"]

    def arrange(**place: object) -> tuple[int, str | None]:
        whole = {"volume_id": vid, "series_id": series, "ordinal": 2, **place}
        reply = client.post("/api/v1/volumes/arrange", json={"volumes": [whole]})
        return reply.status_code, reply.json().get("code")

    assert arrange(ordinal=1) == (409, "volume_taken")
    assert arrange(ordinal=0)[0] == 422
    assert arrange(series_id=None)[0] == 422  # no new_series either
    assert arrange(series_id=999, ordinal=3) == (404, "not_found")
    assert arrange(volume_id=999, ordinal=3) == (404, "not_found")
    assert client.patch("/api/v1/series/999", json={"name": "x"}).status_code == 404
    assert client.post("/api/v1/series/999/merge", json={"into": series}).status_code == 404
    assert client.put("/api/v1/series/order", json={"series_ids": [999]}).status_code == 404


def test_rename_merge_and_order(client: TestClient) -> None:
    cards = _cards(client)
    s, t = cards["S", 1]["series_id"], cards["T", 1]["series_id"]
    assert client.patch(f"/api/v1/series/{s}", json={"name": "T"}).json()["code"] == (
        "series_name_taken"
    )
    assert client.patch(f"/api/v1/series/{s}", json={"name": "Bộ S"}).json()["name"] == "Bộ S"
    assert client.put("/api/v1/series/order", json={"series_ids": [t, s]}).status_code == 204
    assert {v["series_position"] for v in client.get("/api/v1/volumes").json()} == {1, 2}
    merged = client.post(f"/api/v1/series/{t}/merge", json={"into": s})
    assert merged.status_code == 200
    assert set(_cards(client)) == {("Bộ S", 1), ("Bộ S", 2), ("Bộ S", 3)}


def test_a_running_job_holds_its_whole_series(settings: Settings) -> None:
    manager = JobManager(settings.db_path)
    cards = services.library(settings)
    first, second = (v.id for v in cards if v.series_name == "S")
    other = next(v for v in cards if v.series_name == "T")
    release = threading.Event()

    def work(_progress: Progress, _cancel: threading.Event) -> Outcome:
        release.wait(10)
        return Outcome("done", "xong")

    manager.start(first, "translate", work)
    try:
        place = services.Place(volume_id=second, series_id=other.series_id, ordinal=5)
        change = services.Arrangement(volumes=[place])
        busy = services.affected_volumes(settings, change)
        assert set(busy) == {first, second, other.id}
        with pytest.raises(StoreError) as err, manager.idle_volumes(busy):
            pass
        assert "tập 1" in str(err.value)
        with manager.idle_volumes([other.id]):
            pass
    finally:
        release.set()
        manager.close()


def test_reset_shows_what_goes_and_refuses_nonsense(client: TestClient) -> None:
    vid = _cards(client)["S", 1]["id"]
    ask = {"volume_ids": [vid], "notebook": True}
    seen = client.post("/api/v1/reset/preview", json=ask)
    assert seen.status_code == 200
    # The notebook is the series': its other volume is read ahead again too.
    assert [n["volumes"] for n in seen.json()["notebooks"]] == [2]
    assert client.post("/api/v1/reset", json=ask).json() == {
        "lines": 0,
        "hand_edits": 0,
        "backup": None,
    }
    for body, want in (
        ({"volume_ids": [999]}, 404),
        ({"volume_ids": [vid], "chapter_ids": [999]}, 404),
        ({"volume_ids": []}, 422),
        ({"volume_ids": [vid], "translations": False}, 422),
    ):
        for path in ("/api/v1/reset/preview", "/api/v1/reset"):
            assert client.post(path, json=body).status_code == want, (path, body)
    client.delete(f"/api/v1/volumes/{vid}")
    assert client.post("/api/v1/reset", json={"volume_ids": [vid]}).status_code == 409


def test_a_reset_takes_no_more_hand_edits_than_the_reader_agreed_to(
    client: TestClient, settings: Settings
) -> None:
    vid = _cards(client)["S", 1]["id"]
    with open_db(settings.db_path) as conn:
        lines = [s.id for s in repo.list_segments(conn, volume_id=vid)]
    ask = {"volume_ids": [vid], "hand_edits": True}
    client.put(f"/api/v1/segments/{lines[0]}", json={"text": "Một."})
    seen = client.post("/api/v1/reset/preview", json=ask).json()["hand_edits"]
    assert seen == 1
    client.put(f"/api/v1/segments/{lines[1]}", json={"text": "Hai."})  # in another window
    late = client.post("/api/v1/reset", json=ask | {"hand_edits_seen": seen})
    assert (late.status_code, late.json()["code"]) == (409, "reset_changed")
    assert client.post("/api/v1/reset/preview", json=ask).json()["hand_edits"] == 2
    done = client.post("/api/v1/reset", json=ask | {"hand_edits_seen": 2})
    assert done.json()["hand_edits"] == 2


def test_a_reset_holds_off_jobs_of_every_volume_it_touches(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    cards = services.library(settings)
    first, second = (v.id for v in cards if v.series_name == "S")
    asked: list[list[int]] = []
    real = JobManager.idle_volumes

    def idle(self: JobManager, volume_ids: list[int]) -> object:
        asked.append(list(volume_ids))
        return real(self, volume_ids)

    monkeypatch.setattr(JobManager, "idle_volumes", idle)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    for notebook in (False, True):
        body = {"volume_ids": [first], "notebook": notebook}
        assert client.post("/api/v1/reset", json=body).status_code == 200
    assert asked == [[first], [first, second]]
