"""`status` warns about series whose names differ only in Unicode form (NFC/NFD): made before
get_or_create_series compared composed names, each with its own notebook."""

import json
import unicodedata
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, transaction
from yomiflow.interfaces import cli
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

NAME = "Café Tales"


def _library(tmp_path: Path, *, duplicate: bool) -> tuple[Path, int]:
    data = tmp_path / "d"
    settings = Settings(data_dir=data)
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "s.epub", [Chapter("c1.xhtml", "One", "<p>Hello.</p>")])
    conn = connect(settings.db_path)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series=NAME)
    if duplicate:
        with transaction(conn):
            conn.execute(
                "INSERT INTO series (name) VALUES (?)", (unicodedata.normalize("NFD", NAME),)
            )
    conn.close()
    return data, vol


def test_repo_groups_names_that_differ_only_in_form(tmp_path: Path) -> None:
    data, _ = _library(tmp_path, duplicate=True)
    conn = connect(data / "yomiflow.db")
    groups = repo.duplicate_series(conn)
    assert len(groups) == 1 and len(groups[0]) == 2
    assert {unicodedata.normalize("NFC", s.name) for s in groups[0]} == {NAME}


def test_status_warns_and_reports_them(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data, vol = _library(tmp_path, duplicate=True)
    assert cli.main(["--data-dir", str(data), "status", str(vol)]) == 0
    err = capsys.readouterr().err
    assert "cảnh báo:" in err and "Unicode" in err
    assert cli.main(["--data-dir", str(data), "--json", "status", str(vol)]) == 0
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert len(last["data"]["duplicate_series"]) == 1
    assert "translated" in last["data"]  # the old fields stay


def test_no_warning_without_duplicates(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data, vol = _library(tmp_path, duplicate=False)
    assert cli.main(["--data-dir", str(data), "status", str(vol)]) == 0
    assert "cảnh báo:" not in capsys.readouterr().err


def test_a_series_name_in_another_case_is_the_same_series(tmp_path: Path) -> None:
    # Release audit: "Café Tales" and "café tales" made two series, each with its own notebook.
    conn = connect(tmp_path / "s.db")
    first = repo.get_or_create_series(conn, name=NAME)
    assert repo.get_or_create_series(conn, name="café tales") == first
    assert repo.get_or_create_series(conn, name=unicodedata.normalize("NFD", "CAFÉ TALES")) == first
    assert len(repo.list_series(conn)) == 1
    # Where both spellings already exist (made before), the exact one still wins.
    with transaction(conn):
        conn.execute("INSERT INTO series (name) VALUES ('café tales')")
    exact = conn.execute("SELECT id FROM series WHERE name = 'café tales'").fetchone()[0]
    assert repo.get_or_create_series(conn, name="café tales") == exact
