"""Ctrl-C, or a database that takes no more writes, ends the paid calls at once."""

from __future__ import annotations

import _thread
import contextlib
import errno
import gc
import json
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.llm_fakes import InterruptedWait
from support.pipeline import make_translator
from support.yf_helpers import translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Character, Edge
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    RateLimitError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.profiles import PRESETS
from yomiflow.infra.llm.runtime import LLMRunner, StopSignal, call_place
from yomiflow.infra.llm.types import LLMRequest, LLMResult, Message, Usage
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.jobs import manager as jobs
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

CHAPTERS, SCENES, WORKERS = 6, 5, 4


@pytest.fixture(autouse=True)
def _no_garbage_from_other_tests() -> Iterator[None]:
    """Python drops a KeyboardInterrupt raised inside a finalizer, a real Ctrl-C's included.

    Garbage of earlier tests, collected on the main thread at that moment, swallowed the one press
    these tests make (seen on a macOS runner). A run's main thread only waits, so for a user the
    window is tiny. Still one press here: pressing twice would hide a stop that does not work.
    """
    gc.collect()
    gc.disable()
    try:
        yield
    finally:
        gc.enable()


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
    def make(
        _choice: object, settings: Settings, vid: int, budget: object, *_a: object, **_k: object
    ) -> object:
        runner = LLMRunner(
            MockProvider(responder=model),
            budget=budget,  # type: ignore[arg-type]
            recorder=services.runners._Recorder(settings.db_path, vid),
        )
        if isinstance(model, _CtrlC):
            model.runner = runner
        return runner

    monkeypatch.setattr(services.translation, "make_runner", make)
    monkeypatch.setattr(services.review, "make_runner", make)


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
    one_at_a_time = PRESETS["codex-cli"].model_copy(update={"max_parallel": 1})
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
    # The other line had no turn yet: it is missing, not failed.
    failed = "SELECT COUNT(*) FROM translation_attempt WHERE NOT valid"
    assert conn.execute(failed).fetchone()[0] == 0


class _Busy:
    """A vendor that asks for a minute's wait; the user presses Stop while the job waits."""

    name = "busy"

    def __init__(self, cancel: threading.Event) -> None:
        self.cancel, self.calls = cancel, 0

    def complete(self, _request: LLMRequest) -> LLMResult:
        self.calls += 1
        threading.Timer(0.2, self.cancel.set).start()
        raise RateLimitError("429", retry_after=60)


@pytest.mark.parametrize("step", ["prescan", "translate", "auto_review"])
def test_stop_ends_the_wait_before_a_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    settings = _library(tmp_path).model_copy(update={"concurrency": 1})
    conn = connect(settings.db_path)
    if step == "auto_review":  # a finding to resolve
        make_translator(
            settings.db_path, MockProvider(responder=translator_responder)
        ).translate_volume(1)
        services.qa(settings, 1)
    attempts = conn.execute("SELECT COUNT(*) FROM translation_attempt").fetchone()[0]
    cancel = threading.Event()
    busy = _Busy(cancel)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: busy)
    started = time.monotonic()
    with pytest.raises(Cancelled):
        getattr(services, step)(settings, 1, cancel=cancel)
    assert time.monotonic() - started < 10  # not the minute, five times over
    assert busy.calls == 1
    assert conn.execute("SELECT COUNT(*) FROM translation_attempt").fetchone()[0] == attempts


def test_stop_sends_nothing_that_queues_for_a_one_at_a_time_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A model on this computer answers one call at a time: the chapters behind the first had
    passed their last look at Stop, and each still sent its scene."""
    settings = _library(tmp_path)
    cancel = threading.Event()
    asked: list[str] = []
    ended: list[float] = []
    attempts = LLMRunner._attempts

    def watched(
        self: LLMRunner, request: LLMRequest, purpose: str, reserved: float
    ) -> tuple[LLMResult, int]:
        asked.append(purpose)
        try:
            return attempts(self, request, purpose, reserved)
        except Cancelled:
            ended.append(time.monotonic())
            raise

    monkeypatch.setattr(LLMRunner, "_attempts", watched)
    answered: list[float] = []

    def answer(request: LLMRequest) -> str:
        if not cancel.is_set():
            deadline = time.monotonic() + 10
            while len(asked) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.1)  # from asking to standing in the queue
            cancel.set()
            time.sleep(1)
            answered.append(time.monotonic())
        return translator_responder(request)

    mock = MockProvider(responder=answer)
    mock.profile = PRESETS["codex-cli"].model_copy(update={"max_parallel": 1})  # type: ignore[attr-defined]
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    with pytest.raises(Cancelled):
        services.translate(settings, 1, cancel=cancel)
    assert len(asked) >= 2 and len(mock.calls) == 1
    assert ended and max(ended) < answered[0]  # free to store their lines before the slot is
    conn = connect(settings.db_path)
    ids = [s.id for s in repo.list_segments(conn, volume_id=1)]
    assert len(repo.get_translations(conn, ids)) == 2  # the scene that was paid for


@pytest.mark.parametrize(
    ("first_answer", "how", "sent"),
    [
        ("whole", "stop", True),
        ("cut", "stop", True),
        ("none", "stop", False),
        ("whole", "ctrl-c", False),
        ("whole", "closing", False),
    ],
)
def test_stop_lets_queued_calls_through_only_for_work_already_paid_for(
    first_answer: str, how: str, sent: bool
) -> None:
    """The speaker notes of a scene just translated, the second half of a chapter whose reply was
    cut: dropped, the scene kept no notes for good and the chapter was paid for again."""
    asked, busy, free = threading.Event(), threading.Event(), threading.Event()

    def answer(request: LLMRequest) -> str:
        text = request.messages[-1].content
        if text == "first" and first_answer == "cut":
            raise TruncatedError("cut", Usage(output_tokens=9))
        if text == "other":
            busy.set()
            assert free.wait(10)
        return "ok"

    mock = MockProvider(responder=answer)
    mock.profile = PRESETS["codex-cli"].model_copy(update={"max_parallel": 1})  # type: ignore[attr-defined]
    cancel = StopSignal()
    runner = LLMRunner(mock, cancel=cancel)

    def ask(text: str) -> None:
        message = Message(role="user", content=text)
        runner.complete(LLMRequest(model="m", messages=(message,)), purpose="t")

    def other() -> None:
        with call_place(2):
            ask("other")

    def work() -> bool:
        with call_place(1):
            if first_answer != "none":
                with contextlib.suppress(TruncatedError):
                    ask("first")
            asked.set()
            assert busy.wait(10)  # the other chapter has the only slot
            try:
                ask("second")
            except Cancelled:
                return False
            return True

    with ThreadPoolExecutor(2) as pool:
        working = pool.submit(work)
        assert asked.wait(10)
        blocking = pool.submit(other)
        assert busy.wait(10)
        time.sleep(0.1)  # "second" stands in the queue
        {"stop": cancel.set, "ctrl-c": runner.stop_calls, "closing": cancel.set_at_once}[how]()
        try:
            if not sent:
                assert working.result(timeout=5) is False  # at once, not when the slot is free
        finally:
            free.set()
        assert working.result(timeout=10) is sent
        blocking.result(timeout=10)
    assert ("second" in [r.messages[-1].content for r in mock.calls]) is sent


def test_closing_stores_the_good_lines_instead_of_asking_for_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The repair of one line takes longer than the closing program waits: every line was lost."""
    settings = _library(tmp_path)
    cancel = StopSignal()

    def answer(request: LLMRequest) -> str:
        cancel.set_at_once()
        return translator_responder(request).splitlines()[0]  # one line of two

    mock = MockProvider(responder=answer)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    with pytest.raises(Cancelled):
        services.translate(settings.model_copy(update={"concurrency": 1}), 1, cancel=cancel)
    conn = connect(settings.db_path)
    ids = [s.id for s in repo.list_segments(conn, volume_id=1)]
    assert len(mock.calls) == 1 and len(repo.get_translations(conn, ids)) == 1


def test_ctrl_c_ends_the_wait_before_a_retry_in_phase_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path)
    busy = InterruptedWait(translator_responder, good=2)  # the cast list and the first chapter
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: busy)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        services.prescan(settings, 1)
    assert time.monotonic() - started < 10
    assert busy.calls <= 2 + settings.concurrency  # no retry, no further chapter


def test_ctrl_c_ends_the_wait_for_off_peak_hours_in_phase_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path).all_on("deepseek", "deepseek-flash")
    settings = settings.model_copy(update={"offpeak_only": True})
    mock = MockProvider(responder=translator_responder)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    pressed = threading.Event()

    def now() -> datetime:
        if len(mock.calls) < 2:
            return datetime(2026, 12, 6, 12, 0, tzinfo=UTC)  # a Sunday
        if not pressed.is_set():
            pressed.set()
            threading.Timer(0.3, _thread.interrupt_main).start()
        return datetime(2026, 12, 7, 2, 30, tzinfo=UTC)  # full price for another 90 minutes

    monkeypatch.setattr(services.runners, "_utcnow", now)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        services.prescan(settings, 1)
    assert time.monotonic() - started < 10
    assert len(mock.calls) == 2


def test_ctrl_c_during_the_first_chapter_of_phase_1_keeps_its_reply(tmp_path: Path) -> None:
    settings = _library(tmp_path)
    model = _CtrlC(translator_responder, at=2)  # after the cast list
    model.runner = LLMRunner(MockProvider(responder=model))
    with pytest.raises(KeyboardInterrupt):
        run_prescan(
            settings.db_path,
            1,
            map_runner=model.runner,
            map_model="m",
            reduce_runner=model.runner,
            reduce_model="m",
        )
    assert model.calls == 2
    conn = connect(settings.db_path)
    assert conn.execute("SELECT COUNT(*) FROM prescan_result").fetchone()[0] == 2


def test_ctrl_c_while_the_workers_start_still_waits_for_the_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pool forgets a thread whose start() was interrupted, so leaving the pool did not wait
    # for it: seen on a busy runner, where the first reply was not saved yet when the run ended.
    settings = _library(tmp_path)
    start = threading.Thread.start

    def slow_start(thread: threading.Thread) -> None:
        start(thread)
        if thread.name.startswith("ThreadPoolExecutor"):
            time.sleep(1)

    monkeypatch.setattr(threading.Thread, "start", slow_start)

    def slow_reply(request: LLMRequest) -> str:
        time.sleep(0.3)
        return translator_responder(request)

    model = _CtrlC(slow_reply, at=1)
    model.runner = LLMRunner(MockProvider(responder=model))
    t = Translator(settings.db_path, runner=model.runner, model="m", concurrency=1)
    with pytest.raises(KeyboardInterrupt):
        t.translate_volume(1)
    conn = connect(settings.db_path)
    ids = [s.id for s in repo.list_segments(conn, volume_id=1)]
    assert len(repo.get_translations(conn, ids)) == 2


def _wrong_pronouns(tmp_path: Path) -> Settings:
    """Three chapters of one scene, and every line has Rin call Tomo "mày"."""
    settings = Settings(data_dir=tmp_path / "d", concurrency=1)
    settings.ensure_dirs()
    line = "<p>“How are you today, number {0}-{1}?” Rin asked Tomo.</p>"
    chapters = [
        Chapter(f"c{c}.xhtml", f"Part {c}", "".join(line.format(c, i) for i in range(3)))
        for c in range(1, 4)
    ]
    epub = build_epub(tmp_path / "src.epub", chapters)
    with open_db(settings.db_path) as conn:
        import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        bible = load_bible(conn, 1)
        bible.characters = [
            Character(id="rin", code="Rn", name="Rin", gender="female"),
            Character(id="tomo", code="Tm", name="Tomo", gender="male"),
        ]
        bible.edges = [
            Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")
        ]
        save_bible(conn, 1, bible)
    make_translator(
        settings.db_path, MockProvider(responder=translator_responder)
    ).translate_volume(1)
    with open_db(settings.db_path) as conn:
        for seg in repo.list_segments(conn, volume_id=1):
            repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text=f"“Hôm nay mày thế nào, số {seg.ordinal}?” Rin hỏi Tomo.",
                origin="llm",
                model="m",
                cache_key=None,
                notes=f"⟦{seg.ordinal}#1|Rn>Tm⟧",
            )
    services.qa(settings, 1)
    return settings


def _right_pronouns(request: LLMRequest) -> str:
    """Mends every line it is asked about, in the shape that the step asked for."""
    ask = request.messages[-1].content
    fixed = "“Hôm nay cậu thế nào, số {0}?” Rin hỏi Tomo."
    if targets := re.findall(r"CẦN XỬ LÝ #(\d+)", ask):
        decisions = [
            {"ordinal": int(n), "action": "fix", "text": fixed.format(n), "reason": "x"}
            for n in targets
        ]
        return json.dumps({"decisions": decisions})
    numbers = dict.fromkeys(re.findall(r"\[(\d+)\]", ask))
    return "\n".join(f"[{n}] {fixed.format(n)} ⟦{n}#1|Rn>Tm⟧" for n in numbers)


def _wrong_and_listed(settings: Settings) -> tuple[set[int], set[int]]:
    """The lines that still say "mày", and those with an open pronoun warning."""
    with open_db(settings.db_path) as conn:
        ids = [s.id for s in repo.list_segments(conn, volume_id=1)]
        wrong = {i for i, t in repo.get_translations(conn, ids).items() if "mày" in t.text}
        found = repo.list_qa_issues(conn, volume_id=1)
    return wrong, {i.segment_id for i in found if i.segment_id and i.code == "pronoun"}


MENDING: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {
    "fix_pronouns": ((), {}),
    "retranslate_segments": (([],), {"issue_code": "pronoun"}),
    "resolve_issues": ((), {}),
    "translate": ((), {}),  # after a start_over
    "refine": ((), {"mode": "session"}),
    "auto_review": ((), {}),
    "retranslate_for_bible": (({"rin"},), {}),
}


@pytest.mark.parametrize("end", ["stop", "budget"])
@pytest.mark.parametrize("job", MENDING)
def test_a_line_mended_before_the_end_of_a_run_is_not_paid_for_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, job: str, end: str
) -> None:
    settings = _wrong_pronouns(tmp_path)
    if job == "translate":
        services.start_over(settings, 1)
    cancel = threading.Event()
    asked: list[LLMRequest] = []
    resumed = False

    def reply(request: LLMRequest) -> str:
        asked.append(request)
        if not resumed and end == "stop":
            cancel.set()
        elif not resumed and len(asked) == 2:
            raise BudgetExceededError("no money left")
        return _right_pronouns(request)

    mock = MockProvider(responder=reply)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    args, named = MENDING[job]
    before, _ = _wrong_and_listed(settings)
    with pytest.raises((Cancelled, BudgetExceededError)):
        getattr(services, job)(settings, 1, *args, cancel=cancel, **named)
    wrong, listed = _wrong_and_listed(settings)
    assert 0 < len(wrong) < len(before)
    assert listed == wrong
    # A line still to be redone is no new finding: the next step would pay to mend its old text.
    with open_db(settings.db_path) as conn:
        assert "stale" not in {i.code for i in repo.list_qa_issues(conn, volume_id=1)}
    if job not in ("fix_pronouns", "retranslate_segments", "resolve_issues"):
        return  # these also ask about lines without a warning
    asked.clear()
    resumed = True
    getattr(services, job)(settings, 1, *args, **named)
    assert _wrong_and_listed(settings) == (set(), set())
    assert len(asked) == len(wrong) // 3  # one request for each scene left


def test_a_scene_redone_in_part_is_checked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _wrong_pronouns(tmp_path)
    calls: list[LLMRequest] = []

    def reply(request: LLMRequest) -> str:
        calls.append(request)
        if len(calls) == 2:  # the repair of the line that the first reply left out
            raise BudgetExceededError("no money left")
        return "\n".join(_right_pronouns(request).splitlines()[:2])

    mock = MockProvider(responder=reply)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: mock)
    with open_db(settings.db_path) as conn:
        scene = repo.list_scenes(conn, repo.list_chapters(conn, 1)[0].id)[0].id
    with pytest.raises(BudgetExceededError):
        services.retranslate_scene(settings, scene)
    wrong, listed = _wrong_and_listed(settings)
    assert len(wrong) == 7
    assert listed == wrong


# ------------------------------------------------------------------ a database that is full
def _full_after(monkeypatch: pytest.MonkeyPatch, writes: int) -> None:
    """The disk fills up: every translation write past the first few is refused."""
    real = repo.write_machine_translation
    lock, done = threading.Lock(), [0]

    def write(conn: sqlite3.Connection, **kw: object) -> bool:
        with lock:
            done[0] += 1
            full = done[0] > writes
        if full:
            raise sqlite3.OperationalError("database or disk is full")
        return real(conn, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "write_machine_translation", write)


def test_a_failed_write_stops_the_other_chapters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path)
    _full_after(monkeypatch, 4)
    mock = MockProvider(responder=translator_responder)
    with pytest.raises(sqlite3.OperationalError):
        make_translator(settings.db_path, mock).translate_volume(1)
    # Two workers: two scenes saved, then at most the one each was working on.
    assert len(mock.calls) <= 4


def test_an_error_of_one_chapter_leaves_the_others_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path)
    real = Translator._run_chapter

    def run(self: Translator, ctx: object, chapter_id: int, **kw: object) -> None:
        if chapter_id == 1:
            raise KeyError("odd text")
        real(self, ctx, chapter_id, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Translator, "_run_chapter", run)
    mock = MockProvider(responder=translator_responder)
    with pytest.raises(KeyError):
        make_translator(settings.db_path, mock).translate_volume(1)
    assert len(mock.calls) == (CHAPTERS - 1) * SCENES


def test_a_failed_write_stops_the_editor_scenes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path)
    make_translator(
        settings.db_path, MockProvider(responder=translator_responder)
    ).translate_volume(1)
    real = repo.add_event

    def full(
        conn: sqlite3.Connection, *, volume_id: int | None, kind: str, payload: dict[str, object]
    ) -> int:
        if kind == "refine.scene":
            raise sqlite3.OperationalError("database or disk is full")
        return real(conn, volume_id=volume_id, kind=kind, payload=payload)

    monkeypatch.setattr(repo, "add_event", full)
    mock = MockProvider(responder=lambda _r: "OK")
    with pytest.raises(sqlite3.OperationalError):
        make_translator(settings.db_path, mock).refine_volume(1, mode="editor")
    assert len(mock.calls) <= 4


def test_a_full_disk_is_one_vietnamese_line_in_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _library(tmp_path)
    _full_after(monkeypatch, 4)
    _use(monkeypatch, translator_responder)
    assert _cli(settings, tmp_path, "translate", "1") == 1
    err = capsys.readouterr().err
    assert err.count("ổ đĩa đã đầy") == 1
    assert "Traceback" not in err and "disk is full" not in err


def test_a_full_disk_ends_the_job_with_a_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _library(tmp_path)
    real, refused = repo.update_job, [0]

    def update(conn: sqlite3.Connection, job_id: int, **kw: object) -> None:
        # The disk is still full when the job writes its last line; room appears later.
        if kw.get("status") == "failed" and refused[0] < 2:
            refused[0] += 1
            raise sqlite3.OperationalError("database or disk is full")
        real(conn, job_id, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(repo, "update_job", update)
    monkeypatch.setattr(jobs, "SAVE_RETRY_S", 0.01)

    def full(_progress: jobs.Progress, _cancel: threading.Event) -> jobs.Outcome:
        raise OSError(errno.ENOSPC, "No space left on device")

    job_id = jobs.JobManager(settings.db_path).start(1, "translate", full)
    conn = connect(settings.db_path)
    deadline = time.monotonic() + 10
    while (job := repo.get_job(conn, job_id)).status in ("queued", "running"):
        assert time.monotonic() < deadline, "the job never closed"
        time.sleep(0.02)
    assert job.status == "failed" and "ổ đĩa đã đầy" in job.message
    assert (job.outcome_data or {}).get("error_code") == "disk_full"
