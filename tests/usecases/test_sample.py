"""The sample book: YomiFlow's own story, source only, never on the shelf twice."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from yomiflow.content.epub.book import EpubBook
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library import importing
from yomiflow.usecases.library.sample import CHAPTERS, TITLE, write_sample

SAMPLE = "/api/v1/imports/sample"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """As after the first start: no model chosen, no key."""
    made = Settings(data_dir=tmp_path / "data")
    made.ensure_dirs()
    return made


def _shelf(settings: Settings) -> list[repo.VolumeRow]:
    with open_db(settings.db_path) as conn:
        return repo.list_volumes(conn)


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def test_the_sample_is_the_source_text_and_nothing_else(settings: Settings) -> None:
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    res = client.post(SAMPLE)
    assert res.status_code == 200, res.text
    assert (res.json()["chapters"], res.json()["source_lang"]) == (len(CHAPTERS), "en")
    [volume] = _shelf(settings)
    assert (volume.title, volume.series_name, volume.ordinal) == (TITLE, TITLE, 1)
    with open_db(settings.db_path) as conn:
        texts = [s.source_text for s in repo.list_segments(conn, volume_id=volume.id)]
        for line in (block for ch in CHAPTERS for block in ch.blocks if block):
            assert line in texts
        assert _count(conn, "translation") == 0
        assert _count(conn, "llm_call") == 0
        assert _count(conn, "job") == 0


def test_asked_twice_there_is_one_sample(settings: Settings) -> None:
    first = services.import_sample(settings)
    assert services.import_sample(settings) == first
    # Wherever the reader put it, and whatever they called it.
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE series SET name = 'Đọc thử'")
        conn.execute("UPDATE volume SET title = 'Tiệm đèn'")
        conn.commit()
    assert services.import_sample(settings) == first
    assert len(_shelf(settings)) == 1


def test_a_second_click_that_comes_first_is_no_error(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = services.import_sample(settings)
    shelf = repo.list_volumes
    seen: list[int] = []

    def late(conn: sqlite3.Connection, **kw: Any) -> list[repo.VolumeRow]:
        seen.append(1)
        return [] if len(seen) == 1 else shelf(conn, **kw)

    monkeypatch.setattr(repo, "list_volumes", late)
    assert services.import_sample(settings) == first


def test_a_removed_sample_can_be_had_again(settings: Settings) -> None:
    first = services.import_sample(settings)
    services.remove_volume(settings, first.volume_id)
    again = services.import_sample(settings)
    assert again.volume_id != first.volume_id
    assert [v.id for v in _shelf(settings)] == [again.volume_id]


def test_a_failed_import_leaves_nothing(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(scratch))
    with monkeypatch.context() as broken:

        def no_room(*_a: object, **_kw: object) -> None:
            raise OSError(28, "No space left on device")

        broken.setattr(importing, "segment_book", no_room)
        with pytest.raises(OSError, match="No space left"):
            services.import_sample(settings)
    assert _shelf(settings) == []
    assert list(settings.books_dir.iterdir()) == []
    assert list(scratch.iterdir()) == []
    assert services.import_sample(settings).chapters == len(CHAPTERS)


def test_the_sample_is_the_same_file_every_time(tmp_path: Path) -> None:
    one, two = write_sample(tmp_path / "a"), write_sample(tmp_path / "b")
    assert one.read_bytes() == two.read_bytes()
    assert EpubBook.open(one).title == TITLE
