"""API v1: books that wait with a guess before they are imported (ADR-0028)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.content.formats import calibre
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services import incoming

API = "/api/v1/imports"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    made = Settings(data_dir=tmp_path / "data").all_on("echo")
    made.ensure_dirs()
    return made


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(base_url="http://localhost", app=create_app(settings))


def _epub(tmp_path: Path, title: str) -> bytes:
    body = f"<h1>One</h1><p>Line of {title}.</p>"
    return build_epub(
        tmp_path / "b.epub", [Chapter("c.xhtml", "One", body)], title=title
    ).read_bytes()


def _stage(client: TestClient, data: bytes, name: str = "book.epub") -> dict[str, object]:
    res = client.post(API, files={"file": (name, data)})
    assert res.status_code == 201, res.text
    found: dict[str, object] = res.json()
    return found


def _waiting(settings: Settings) -> list[Path]:
    root = settings.data_dir / "staging"
    return sorted(root.iterdir()) if root.exists() else []


def test_a_book_waits_then_is_imported_as_told(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    data = _epub(tmp_path, "Lantern Days! Vol. 1")
    first = _stage(client, data)
    assert (first["series"], first["known_series"], first["volume"]) == ("Lantern Days!", False, 1)
    assert client.get("/api/v1/volumes").json() == []  # nothing is on the shelf yet
    body = {"series": "Lantern Days!", "volume": 1, "title": "Đèn lồng"}
    done = client.post(f"{API}/{first['id']}/commit", json=body)
    assert done.status_code == 201, done.text
    [card] = client.get("/api/v1/volumes").json()
    assert (card["id"], card["title"], card["ordinal"]) == (done.json()["volume_id"], "Đèn lồng", 1)
    assert _waiting(settings) == []
    assert not list(settings.data_dir.glob("*.upload"))

    # The next one finds the series, and the same file is recognised wherever it would go.
    second = _stage(client, _epub(tmp_path, "Lantern Days - Volume 2"))
    assert (second["series"], second["known_series"]) == ("Lantern Days!", True)
    again = _stage(client, data)
    assert again["same_book"] == {
        "volume_id": card["id"],
        "series_name": "Lantern Days!",
        "ordinal": 1,
    }


def test_a_refused_import_keeps_waiting(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    one = _stage(client, _epub(tmp_path, "Fern Vol. 1"))
    two = _stage(client, _epub(tmp_path, "Fern Volume 1"))
    assert client.post(f"{API}/{one['id']}/commit", json={"series": "Fern", "volume": 1}).is_success
    taken = client.post(f"{API}/{two['id']}/commit", json={"series": "Fern", "volume": 1})
    assert (taken.status_code, taken.json()["code"]) == (409, "volume_taken")
    assert len(_waiting(settings)) == 1
    assert client.post(f"{API}/{two['id']}/commit", json={"series": "Fern"}).status_code == 201
    gone = client.post(f"{API}/{two['id']}/commit", json={})
    assert (gone.status_code, gone.json()["code"]) == (409, "import_gone")


def test_text_waits_too_and_takes_its_encoding(client: TestClient) -> None:
    text = "Chapter 1\n\nCafé at dawn.\n\nChapter 2\n\nThe end.\n".encode("cp1252")
    book = _stage(client, text, "quiet_harbour_v07.txt")
    assert (book["kind"], book["title"], book["volume"]) == ("txt", "quiet_harbour_v07", 7)
    assert book["has_cover"] is False
    assert client.get(f"{API}/{book['id']}/cover").status_code == 404
    body = {"series": "Quiet Harbour", "volume": 7, "encoding": "cp1252", "source_lang": "en"}
    done = client.post(f"{API}/{book['id']}/commit", json=body)
    assert done.status_code == 201, done.text
    lines = client.get(f"/api/v1/volumes/{done.json()['volume_id']}/segments").json()
    assert any("Café" in row["segment"]["source_text"] for row in lines)


def test_unusable_files_are_refused_at_once(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = client.post(API, files={"file": ("a.epub", b"PK\x03\x04 nonsense")})
    assert broken.status_code == 422 and broken.json()["code"] == "file_zip_broken"
    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: None)
    mobi = client.post(API, files={"file": ("a.mobi", b"\0" * 60 + b"BOOKMOBI" + b"\0" * 40)})
    assert mobi.status_code == 422 and mobi.json()["code"] == "calibre_missing"
    assert _waiting(settings) == []
    assert not list(settings.data_dir.glob("*.upload"))


@pytest.mark.parametrize("bad", ["0" * 32, "..", "books", "%2e%2e%2fbooks", "A" * 32])
def test_an_id_never_names_another_folder(client: TestClient, settings: Settings, bad: str) -> None:
    keep = settings.books_dir / "keep.txt"
    keep.write_text("x", encoding="utf-8")
    (settings.data_dir / "staging").mkdir()
    assert client.get(f"{API}/{bad}/cover").status_code in {404, 409}
    assert client.post(f"{API}/{bad}/commit", json={}).status_code in {404, 405, 409}
    client.delete(f"{API}/{bad}")
    assert keep.exists() and settings.db_path.exists()


def test_dropped_and_forgotten_books_leave_nothing(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    first = _stage(client, _epub(tmp_path, "A"))
    assert client.delete(f"{API}/{first['id']}").status_code == 204
    assert client.delete(f"{API}/{first['id']}").status_code == 204
    assert _waiting(settings) == []
    old, fresh = _stage(client, _epub(tmp_path, "B")), _stage(client, _epub(tmp_path, "C"))
    day_ago = time.time() - 25 * 3600
    os.utime(settings.data_dir / "staging" / str(old["id"]), (day_ago, day_ago))
    settings.books_dir.mkdir(parents=True, exist_ok=True)
    halves = [
        settings.data_dir / "tmpab12_xyz.upload",
        settings.books_dir / ".import-ab12_xyz.part",
        settings.books_dir / ".0123456789abcdef-ab12_xyz.part",  # as 0.6.2 named it
    ]
    own = [settings.data_dir / "backup.upload", settings.books_dir / ".download.part"]
    own.append(settings.books_dir / ".novel-20261201.part")
    recent = settings.data_dir / "tmpcd34_xyz.upload"  # another window may still be writing it
    for path in (*halves, *own, recent):
        path.write_bytes(b"half")
    for path in (*halves, *own):
        os.utime(path, (day_ago, day_ago))
    create_app(settings)  # the app starts again
    assert [f.name for f in _waiting(settings)] == [fresh["id"]]
    assert recent.exists() and not any(path.exists() for path in halves)
    assert all(path.exists() for path in own)  # files of the user's, however old
    assert services.sweep_incoming(settings, older_than_s=-1) == 1


def test_a_book_being_imported_is_not_swept(
    client: TestClient, settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = _stage(client, _epub(tmp_path, "A"))
    day_ago = time.time() - 25 * 3600
    os.utime(settings.data_dir / "staging" / str(book["id"]), (day_ago, day_ago))
    real = services.import_book

    def slow(*args: Any, **kwargs: Any) -> services.Imported:
        create_app(settings)  # a second window starts while the import runs
        return real(*args, **kwargs)

    monkeypatch.setattr(incoming, "import_book", slow)
    assert client.post(f"{API}/{book['id']}/commit", json={}).status_code == 201


@pytest.mark.parametrize(
    ("text", "warn"),
    [
        ("这是一个很长的故事。每天晚上、小猫坐在窗台上看星星。", True),
        ("そして、子猫は毎晩窓辺に座って星を見ていました。", False),
        ("A kitten watched the stars from the window every night.", False),
        ("Mỗi đêm, chú mèo nhỏ ngồi bên cửa sổ và ngắm nhìn những vì sao.", True),
    ],
)
def test_language_warning_at_staging(
    client: TestClient, tmp_path: Path, text: str, warn: bool
) -> None:
    data = build_epub(
        tmp_path / "b.epub", [Chapter("c.xhtml", "One", f"<p>{text * 8}</p>")]
    ).read_bytes()
    assert _stage(client, data)["language_warning"] is warn
    assert _stage(client, (text * 8).encode(), "story.txt")["language_warning"] is warn
