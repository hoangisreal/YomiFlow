"""Ctrl-C ends the paid calls at once."""

from __future__ import annotations

import _thread
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from epub_builder import Chapter, build_epub
from yf_helpers import translator_responder

from yomiflow import cli, services
from yomiflow.config import Settings
from yomiflow.llm.errors import TransientError
from yomiflow.llm.mock import MockProvider
from yomiflow.llm.profiles import PRESETS
from yomiflow.llm.runtime import LLMRunner
from yomiflow.llm.types import LLMRequest
from yomiflow.project import import_epub
from yomiflow.store import repo
from yomiflow.store.db import connect
from yomiflow.translate.engine import Translator

CHAPTERS, SCENES, WORKERS = 6, 5, 4


def _library(tmp_path: Path) -> Settings:
    """Six chapters of five two-line scenes, as volume 1 of a data folder."""
    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    scene = "<p>The lamp went out in room {0}.</p><p>Nobody spoke for a while there.</p>"
    chapters = [
        Chapter(f"c{c}.xhtml", f"Part {c}", "<hr/>".join(scene.format(s) for s in range(SCENES)))
        for c in range(1, CHAPTERS + 1)
    ]
    epub = build_epub(tmp_path / "src.epub", chapters)
    conn = connect(settings.db_path)
    vol = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    assert vol == 1
    assert sum(len(repo.list_scenes(conn, c.id)) for c in repo.list_chapters(conn, vol)) == 30
    conn.close()
    return settings


class _CtrlC:
    """A model that answers normally until its ``at``-th call, where the user presses Ctrl-C.
    Calls in flight then answer only once the stop was noticed; ``late`` counts new ones."""

    def __init__(self, reply: Callable[[LLMRequest], str], at: int = 6) -> None:
        self.reply, self.at = reply, at
        self.runner: LLMRunner | None = None
        self.calls = self.late = 0
        self.lock = threading.Lock()

    def __call__(self, request: LLMRequest) -> str:
        assert self.runner is not None
        with self.lock:
            self.calls += 1
            nth = self.calls
            self.late += self.runner._stopped.is_set()
        if nth == self.at:
            _thread.interrupt_main()
        if nth >= self.at:
            assert self.runner._stopped.wait(10), "Ctrl-C was not noticed"
        return self.reply(request)


def _cli(settings: Settings, tmp_path: Path, *command: str) -> int:
    config = tmp_path / "c.toml"
    config.write_text('[models]\nfallback = "none"\n', encoding="utf-8")
    return cli.main(
        ["--config", str(config), "--data-dir", str(settings.data_dir), "--yes", *command]
    )


def _use(monkeypatch: pytest.MonkeyPatch, model: Callable[[LLMRequest], str]) -> None:
    def make(_choice: object, settings: Settings, vid: int, budget: object, *_a: object) -> object:
        runner = LLMRunner(
            MockProvider(responder=model),
            budget=budget,  # type: ignore[arg-type]
            recorder=services._Recorder(settings.db_path, vid),
        )
        if isinstance(model, _CtrlC):
            model.runner = runner
        return runner

    monkeypatch.setattr(services, "make_runner", make)


@pytest.mark.parametrize(
    "command",
    [("translate", "1"), ("refine", "1"), ("refine", "1", "--mode", "editor")],
    ids=["translate", "session", "editor"],
)
def test_one_ctrl_c_sends_no_further_paid_call(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    command: tuple[str, ...],
) -> None:
    settings = _library(tmp_path)
    if command[0] == "refine":
        _use(monkeypatch, translator_responder)
        assert _cli(settings, tmp_path, "translate", "1") == 0
    model = _CtrlC(translator_responder if command[0] == "translate" else lambda _r: "OK")
    _use(monkeypatch, model)
    assert _cli(settings, tmp_path, *command) == 130
    assert model.late == 0
    assert model.calls <= model.at + WORKERS - 1  # only what was already in flight
    assert "đang dừng ngay" in caplog.text and "đã dừng" in capsys.readouterr().err

    # Every reply that came back is saved: a rerun pays only for the rest.
    paid = model.calls
    rest = MockProvider(responder=model.reply)
    _use(monkeypatch, lambda request: rest.complete(request).text)
    assert _cli(settings, tmp_path, *command) == 0
    assert paid + len(rest.calls) == CHAPTERS * SCENES


def test_ctrl_c_also_ends_retries_and_calls_queued_behind_a_one_at_a_time_provider(
    tmp_path: Path,
) -> None:
    settings = _library(tmp_path)

    def busy(_request: LLMRequest) -> str:
        raise TransientError("busy")

    model = _CtrlC(busy, at=1)
    provider = MockProvider(responder=model)
    one_at_a_time = PRESETS["chatgpt"].model_copy(update={"max_parallel": 1})
    provider.profile = one_at_a_time  # type: ignore[attr-defined]
    model.runner = LLMRunner(provider)  # the real backoff: waiting it out would take minutes
    t = Translator(settings.db_path, runner=model.runner, model="m", concurrency=WORKERS)
    with pytest.raises(KeyboardInterrupt):
        t.translate_volume(1)
    assert model.calls == 1
    conn = connect(settings.db_path)
    failed = conn.execute("SELECT COUNT(*) FROM translation_attempt").fetchone()[0]
    assert failed == 0  # stopped, not failed


def test_ctrl_c_during_a_repair_keeps_the_lines_already_paid_for(tmp_path: Path) -> None:
    settings = _library(tmp_path)

    def half(request: LLMRequest) -> str:
        reply = translator_responder(request)
        return reply.splitlines()[0]  # the second line is missing: a repair request is due

    model = _CtrlC(half, at=1)
    model.runner = LLMRunner(MockProvider(responder=model))
    t = Translator(settings.db_path, runner=model.runner, model="m", concurrency=1)
    with pytest.raises(KeyboardInterrupt):
        t.translate_volume(1)
    assert model.calls == 1
    conn = connect(settings.db_path)
    ids = [s.id for s in repo.list_segments(conn, volume_id=1)]
    assert len(repo.get_translations(conn, ids)) == 1
