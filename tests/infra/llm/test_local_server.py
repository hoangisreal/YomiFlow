"""A local model server (Ollama, LM Studio) that is not running is named as such, not as a
missing key, and the CLI says so at once instead of retrying for ~40 s."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.llm import connections
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub


@pytest.fixture
def nothing_listens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connections, "listening", lambda _host, _port: False)


def _local(tmp_path: Path) -> Settings:
    s = Settings(data_dir=tmp_path / "d").all_on("ollama")
    return s.model_copy(update={"translate": ModelChoice.parse("ollama:qwen3:8b")})


def test_readiness_names_a_stopped_server(tmp_path: Path, nothing_listens: None) -> None:
    settings = _local(tmp_path)
    (row, *_rest) = services.stage_readiness(settings, ("translate",))
    assert (row.status, row.label) == ("not_running", "Ollama")
    with pytest.raises(services.ModelNotReadyError) as err:
        services.require_ready(settings, ("translate",))
    assert code_of(err.value) == ("ai_not_running", {"app": "Ollama", "models": "ollama:qwen3:8b"})
    assert "Ollama chưa chạy" in str(err.value) and "Kiểm tra lại" in str(err.value)


def test_readiness_names_a_signed_out_plan(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d").model_copy(
        update={"translate": ModelChoice.parse("chatgpt:gpt-5")}
    )
    with pytest.raises(services.ModelNotReadyError) as err:
        services.require_ready(settings, ("translate",))
    code, params = code_of(err.value) or ("", {})
    assert code == "ai_signed_out" and str(params["app"]).startswith("ChatGPT")


def test_cli_stops_at_once_when_the_server_is_down(
    tmp_path: Path, nothing_listens: None, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    argv = ["--data-dir", str(tmp_path / "d"), "--all-models", "ollama:qwen3:8b", "--json"]
    started = time.perf_counter()
    assert cli.main([*argv, "translate", str(vid)]) == cli.ExitCode.ERROR
    assert time.perf_counter() - started < 5  # no backoff against a closed port
    (row,) = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert row["error"]["type"] == "LocalServerDownError"
    assert "Ollama chưa chạy" in row["error"]["message"]
