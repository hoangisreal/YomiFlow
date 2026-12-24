"""Small release-audit fixes: NFC input, capped concurrency, no script/style text
for the model, private data files, a JSON body limit, https for OPENAI_BASE_URL."""

from __future__ import annotations

import logging
import os
import stat
import sys
import unicodedata
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lxml import etree

from yomiflow.content.bible.match import TermMatcher
from yomiflow.content.segment.placeholder import build_skeleton
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.openai_compat import OpenAICompatProvider
from yomiflow.infra.llm.profiles import ProviderProfile
from yomiflow.infra.store.db import connect
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings
from yomiflow.usecases.file_log import add_file_log

pytestmark = pytest.mark.contract
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def test_terms_match_whatever_unicode_form_the_book_uses() -> None:
    nfd = unicodedata.normalize("NFD", "Cà phê Đen ở Café")
    assert TermMatcher(["Café", "cà phê"]).found(nfd) == {"café", "cà phê"}
    # Hits keep the caller's spelling: usage and QA look them up by the key they passed.
    stored = unicodedata.normalize("NFD", "Amélie")
    assert TermMatcher([stored]).found("Then Amélie came.") == {stored.lower()}


def test_notebook_usage_counts_a_name_stored_decomposed(tmp_path: Path) -> None:
    # An NFD name made /bible/usage raise KeyError.
    from support.epub_builder import Chapter, build_epub

    from yomiflow.content.bible.io import load_bible, save_bible
    from yomiflow.content.bible.model import Character
    from yomiflow.content.bible.usage import usage
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import connect
    from yomiflow.usecases.library.importing import import_epub

    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>Then Amélie came.</p>")])
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    sid = repo.get_volume(conn, vid).series_id
    bible = load_bible(conn, sid)
    bible.characters.append(Character(id="am", name=unicodedata.normalize("NFD", "Amélie")))
    save_bible(conn, sid, bible)
    rows = repo.list_segments(conn, volume_id=vid)
    found = usage(load_bible(conn, sid), rows, {})
    assert [(e.key, e.hits) for e in found if e.kind == "character"] == [("am", 1)]


def test_concurrency_has_a_ceiling(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        cli.main(["--concurrency", "500", "status", "1"])
    assert exit_.value.code == 2 and "16" in capsys.readouterr().err
    with pytest.raises(ValueError):
        Settings(concurrency=500)


def test_script_and_style_inside_a_paragraph_are_not_prose() -> None:
    block = etree.fromstring(
        '<p xmlns="http://www.w3.org/1999/xhtml">Hello <script>var key = "x";</script>'
        "there<style>p { color: red }</style>.</p>"
    )
    sk = build_skeleton(block)
    assert "var key" not in sk.text and "color" not in sk.text
    assert sk.plain == "Hello there."


@POSIX
def test_data_files_are_private(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    assert stat.S_IMODE(settings.data_dir.stat().st_mode) == 0o700
    connect(settings.db_path).close()
    assert stat.S_IMODE(settings.db_path.stat().st_mode) == 0o600
    # A data folder made before (0755): the -wal file of a new database, which holds book text,
    # is private while the connection is open too.
    old = tmp_path / "old"
    old.mkdir(mode=0o755)
    conn = connect(old / "y.db")
    try:
        conn.execute("CREATE TABLE t (x)")
        assert stat.S_IMODE((old / "y.db-wal").stat().st_mode) == 0o600
    finally:
        conn.close()
    add_file_log(settings)
    try:
        log = settings.data_dir / "logs" / "yomiflow.log"
        assert stat.S_IMODE(log.stat().st_mode) == 0o600
        assert stat.S_IMODE(log.parent.stat().st_mode) == 0o700
    finally:
        root = logging.getLogger()
        for h in [h for h in root.handlers if getattr(h, "baseFilename", "").endswith(".log")]:
            root.removeHandler(h)
            h.close()


def test_a_huge_json_body_is_refused_before_it_is_read(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path).all_on("echo"))
    with TestClient(base_url="http://localhost", app=app) as client:
        big = "x" * (9 << 20)
        reply = client.put("/api/v1/settings/budget", json={"budget_usd": 1, "pad": big})
        assert reply.status_code == 413 and reply.json()["code"] == "body_too_large"

        # A chunked body (no Content-Length) was read whole into memory.
        def chunks(total: int) -> Iterator[bytes]:
            yield b'{"budget_usd": 2, "pad": "'
            for _ in range(total):
                yield b"x" * (1 << 20)
            yield b'"}'

        headers = {"content-type": "application/json"}
        huge = client.put("/api/v1/settings/budget", content=chunks(9), headers=headers)
        assert huge.status_code == 413
        parts = iter([b'{"budget_usd": ', b"2}"])  # small and chunked: read and replayed whole
        small = client.put("/api/v1/settings/budget", content=parts, headers=headers)
        assert small.status_code == 200 and small.json()["budget_usd"] == 2


def test_openai_base_url_from_the_environment_must_be_https(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A profile without base_url lets the SDK read OPENAI_BASE_URL: the key must not follow it
    # over plain http to another machine.
    monkeypatch.setenv("OPENAI_BASE_URL", "http://203.0.113.9/v1")
    monkeypatch.setenv("TEST_KEY_ENV", "sk-test-000000000000")
    profile = ProviderProfile(name="plain", kind="openai", api_key_env="TEST_KEY_ENV")
    with pytest.raises(ProviderError, match="https"):
        OpenAICompatProvider(profile)
    monkeypatch.setenv("OPENAI_BASE_URL", "https://gw.example/v1")
    assert OpenAICompatProvider(profile)._client.base_url.host == "gw.example"
    os.environ.pop("OPENAI_BASE_URL", None)
