"""An optional model without its key is left out: the built-in default fallback (never chosen by
the user) only at INFO, a model the user chose warned once per process, not on every run."""

import logging
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.infra.store.db import connect
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub

DEFAULT_FALLBACK = Settings.model_fields["fallback"].default


def _settings(tmp_path: Path, fallback: ModelChoice) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings = settings.model_copy(update={"fallback": fallback})
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "s.epub", [Chapter("c1.xhtml", "One", "<p>Hello.</p>")])
    conn = connect(settings.db_path)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    conn.close()
    return settings, vol


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GEMINI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(services.translation, "_skipped_said", set())


def test_the_default_fallback_without_a_key_is_not_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    assert DEFAULT_FALLBACK is not None and DEFAULT_FALLBACK.provider == "gemini"
    settings, vol = _settings(tmp_path, DEFAULT_FALLBACK)
    with caplog.at_level(logging.INFO, logger="yomiflow.usecases.services"):
        services.translator(settings, vol)
    said = [r for r in caplog.records if "bỏ qua model dự phòng" in r.getMessage()]
    assert said and all(r.levelno == logging.INFO for r in said)


def test_a_chosen_fallback_without_a_key_warns_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    settings, vol = _settings(tmp_path, ModelChoice.parse("openrouter:some/model"))
    with caplog.at_level(logging.INFO, logger="yomiflow.usecases.services"):
        services.translator(settings, vol)
        services.translator(settings, vol)
    warned = [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and "bỏ qua model dự phòng" in r.getMessage()
    ]
    assert len(warned) == 1
