"""Background job dispatch (job_fn), concurrency guards (JobManager) and series locking."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from support.yf_helpers import fixture_volume

from yomiflow.content.bible.model import Bible, Character, Edge
from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import BudgetExceededError, NetworkDownError
from yomiflow.infra.store import repo
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.jobs.kinds import (
    _WORK,
    JOB_KINDS,
    CompareSpec,
    LineSelection,
    UnknownJobError,
    job_fn,
)
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome
from yomiflow.shared.errors import Cancelled, code_of
from yomiflow.usecases import comparing, pipeline, services
from yomiflow.usecases.config import Settings


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def test_job_fn_rejects_unknown_kind_and_missing_required_specs(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path).all_on("echo")
    with pytest.raises(UnknownJobError):
        job_fn(settings, 1, "not-a-kind")
    with pytest.raises(UnknownJobError):
        job_fn(settings, 1, "scene")
    with pytest.raises(UnknownJobError):
        job_fn(settings, 1, "segments")
    with pytest.raises(UnknownJobError):
        job_fn(settings, 1, "segments", lines=LineSelection())
    with pytest.raises(UnknownJobError):
        job_fn(settings, 1, "compare")


def test_every_kind_the_api_takes_has_its_work() -> None:
    assert set(_WORK) == JOB_KINDS


def test_job_fn_maps_every_kind_to_its_structured_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(data_dir=tmp_path).all_on("echo")
    cancel = threading.Event()
    noop = lambda _p, _m: None  # noqa: E731

    # prescan: clean vs partial map failures
    fake_bible = Bible(
        series="S",
        characters=[Character(id="a", name="A")],
        edges=[Edge(src="a", dst="b", self_term="tớ", other_term="cậu")],
    )
    monkeypatch.setattr(services, "prescan", lambda *_a, **_k: fake_bible)
    monkeypatch.setattr(services, "prescan_map_failures", lambda *_a, **_k: [])
    out = job_fn(settings, 1, "prescan")(noop, cancel)
    assert out.code == "prescan" and out.data == {"characters": 1, "edges": 1}

    monkeypatch.setattr(services, "prescan_map_failures", lambda *_a, **_k: [2, 4])
    out = job_fn(settings, 1, "prescan")(noop, cancel)
    assert out.code == "prescan_partial" and out.data["chapters"] == "2, 4"

    # translate, scene, bible-retranslate, pronoun-fix, refine
    monkeypatch.setattr(
        services,
        "translate",
        lambda *_a, **_k: RunStats(segments_written=8, segments_cached=2, segments_failed=1),
    )
    out = job_fn(settings, 1, "translate")(noop, cancel)
    assert out.code == "translate" and out.data == {"written": 8, "cached": 2, "failed": 1}

    monkeypatch.setattr(
        services,
        "retranslate_scene",
        lambda *_a, **_k: RunStats(segments_written=3, segments_failed=0),
    )
    out = job_fn(settings, 1, "scene", scene_id=7)(noop, cancel)
    assert out.code == "scene" and out.data == {"written": 3, "failed": 0}

    monkeypatch.setattr(
        services,
        "retranslate_for_bible",
        lambda *_a, **_k: RunStats(scenes=2, segments_failed=1),
    )
    out = job_fn(settings, 1, "bible-retranslate", chars="rin,tomo")(noop, cancel)
    assert out.code == "bible_retranslate" and out.data == {"scenes": 2, "failed": 1}

    monkeypatch.setattr(
        services, "fix_pronouns", lambda *_a, **_k: RunStats(segments_written=4, segments_failed=0)
    )
    out = job_fn(settings, 1, "pronoun-fix")(noop, cancel)
    assert out.code == "pronoun_fix" and out.data == {"written": 4, "failed": 0}

    monkeypatch.setattr(
        services, "refine", lambda *_a, **_k: RunStats(segments_written=5, segments_failed=2)
    )
    out = job_fn(settings, 1, "refine")(noop, cancel)
    assert out.code == "refine" and out.data == {"written": 5, "failed": 2}

    # segments: skipped vs written
    monkeypatch.setattr(
        services,
        "retranslate_segments",
        lambda *_a, **_k: RunStats(
            segments_sent=0, skipped_locked=2, skipped_untranslated=1, skipped_missing=1
        ),
    )
    sel = LineSelection(segment_ids=(1, 2))
    out = job_fn(settings, 1, "segments", lines=sel)(noop, cancel)
    assert out.code == "segments_skipped" and out.data == {
        "locked": 2,
        "untranslated": 1,
        "missing": 1,
    }

    monkeypatch.setattr(
        services,
        "retranslate_segments",
        lambda *_a, **_k: RunStats(segments_sent=2, segments_written=2, segments_failed=0),
    )
    out = job_fn(settings, 1, "segments", lines=sel)(noop, cancel)
    assert out.code == "segments" and out.data == {"written": 2, "failed": 0}

    # compare (never leaks model names into job outcome message)
    monkeypatch.setattr(
        comparing,
        "compare",
        lambda *_a, **_k: SimpleNamespace(chapter="Chapter One", run_id=42, labels=["A", "B"]),
    )
    out = job_fn(settings, 1, "compare", compare=CompareSpec(("echo:a", "echo:b")))(noop, cancel)
    assert out.code == "compare"
    assert out.data == {"chapter": "Chapter One", "run": 42, "models": 2}
    assert "echo:a" not in out.message and "echo:b" not in out.message

    # automatic mode outcomes: done clean, done with findings left, failed lines (ADR-0025)
    monkeypatch.setattr(
        pipeline,
        "run_auto",
        lambda *_a, **_k: SimpleNamespace(
            written=7,
            failed=0,
            stopped_on_errors=False,
            to_check=False,
            file="S 1.epub",
            fixed=2,
            dismissed=1,
            escalated=0,
            redo_written=3,
            open_issues=0,
            score=88,
        ),
    )
    out = job_fn(settings, 1, "auto")(noop, cancel)
    assert out.code == "auto_exported" and out.data == {
        "file": "S 1.epub",
        "written": 7,
        "fixed": 2,
        "dismissed": 1,
        "escalated": 0,
        "open": 0,
        "redo_written": 3,
        "score": 88,
    }
    monkeypatch.setattr(
        pipeline,
        "run_auto",
        lambda *_a, **_k: SimpleNamespace(
            written=7,
            failed=0,
            stopped_on_errors=False,
            to_check=False,
            file="S 1.epub",
            fixed=2,
            dismissed=1,
            escalated=2,
            redo_written=3,
            open_issues=2,
            score=None,
        ),
    )
    out = job_fn(settings, 1, "auto")(noop, cancel)
    assert out.code == "auto_exported_open" and out.data["open"] == 2 and "score" not in out.data
    monkeypatch.setattr(
        pipeline,
        "run_auto",
        lambda *_a, **_k: SimpleNamespace(written=3, failed=2, stopped_on_errors=True),
    )
    out = job_fn(settings, 1, "auto")(noop, cancel)
    assert out.code == "pipeline_failed" and out.data == {"failed": 2}

    # pipeline outcomes: review_pairs, review, failed, done, and sample
    monkeypatch.setattr(
        pipeline,
        "run",
        lambda *_a, **_k: SimpleNamespace(stopped_for_review=True, written=0, failed=0),
    )
    monkeypatch.setattr(services, "flagged_pairs", lambda *_a, **_k: 3)
    out = job_fn(settings, 1, "pipeline", review_characters=True)(noop, cancel)
    assert out.code == "pipeline_review_pairs" and out.data == {"pairs": 3}

    monkeypatch.setattr(services, "flagged_pairs", lambda *_a, **_k: 0)
    out = job_fn(settings, 1, "pipeline", review_characters=True)(noop, cancel)
    assert out.code == "pipeline_review"

    monkeypatch.setattr(
        pipeline,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            stopped_for_review=False, written=10, failed=2, stopped_on_errors=True
        ),
    )
    out = job_fn(settings, 1, "pipeline")(noop, cancel)
    assert out.code == "pipeline_failed" and out.data == {"failed": 2}

    monkeypatch.setattr(
        pipeline,
        "run",
        lambda *_a, **_k: SimpleNamespace(
            stopped_for_review=False, written=10, failed=0, stopped_on_errors=False
        ),
    )
    out = job_fn(settings, 1, "pipeline")(noop, cancel)
    assert out.code == "pipeline_done" and out.data == {"written": 10}

    monkeypatch.setattr(
        services, "sample_chapter", lambda *_a, **_k: SimpleNamespace(chapter_id=1, title="Ch 1")
    )
    out = job_fn(settings, 1, "sample")(noop, cancel)
    assert out.code == "sample" and out.data == {"chapter": "Ch 1", "written": 10, "failed": 0}

    # reference-learn & qa
    monkeypatch.setattr(
        services,
        "learn_from_reference",
        lambda *_a, **_k: SimpleNamespace(
            added=3, updated=1, confirmed=2, proposals=4, failed_batches=0
        ),
    )
    out = job_fn(settings, 1, "reference-learn")(noop, cancel)
    assert out.code == "reference_learn" and out.data == {
        "added": 3,
        "updated": 1,
        "confirmed": 2,
        "proposals": 4,
        "failed": 0,
    }

    monkeypatch.setattr(services, "qa", lambda *_a, **_k: [1, 2, 3])
    out = job_fn(settings, 1, "qa")(noop, cancel)
    assert out.code == "qa" and out.data == {"issues": 3}


def test_job_progress_is_logged_once_and_the_outcome_is_the_last_line(tmp_path: Path) -> None:
    db_path, conn, vol = fixture_volume(tmp_path)
    manager = JobManager(db_path)

    def work(progress: Any, _cancel: threading.Event) -> Outcome:
        progress(0.25, "cảnh 1")
        progress(0.25, "cảnh 1")  # identical update: not stored twice
        progress(0.5, "cảnh 2")
        return Outcome("qa", "ok")

    try:
        job_id = manager.start(vol, "qa", work)
        for _ in range(200):
            if manager.running(vol) is None:
                break
            time.sleep(0.01)
        assert manager.running(vol) is None
        entries, has_more = repo.list_job_log(conn, job_id, limit=10)
        assert [e.message for e in entries] == ["cảnh 1", "cảnh 2", "ok"]
        assert entries[-1].progress == 1.0 and has_more is False
    finally:
        manager.close()


def test_job_manager_concurrency_guards_settings_lock_and_series_conflicts(tmp_path: Path) -> None:
    db_path, conn, vol = fixture_volume(tmp_path)
    series_id = repo.get_volume(conn, vol).series_id
    manager = JobManager(db_path)

    started = threading.Event()
    release = threading.Event()

    def slow_job(_p: Any, _c: threading.Event) -> Outcome:
        started.set()
        release.wait(timeout=5.0)
        return Outcome("qa", "ok")

    def wait_idle() -> None:
        import time

        for _ in range(200):
            if manager.running(vol) is None and manager.running_series(series_id) is None:
                return
            time.sleep(0.01)
        raise AssertionError("job did not become idle")

    try:
        jid, created = manager.start_or_get(vol, "qa", slow_job)
        assert created is True
        assert started.wait(timeout=3.0)

        # Second start on same volume returns existing job id with created=False.
        same_id, created2 = manager.start_or_get(vol, "qa", slow_job)
        assert (same_id, created2) == (jid, False)

        # Settings write is blocked while any job runs, whereas budget write is allowed.
        with pytest.raises(services.SettingsBusyError) as busy_cfg, manager.settings_write():
            pass
        assert _code(busy_cfg.value) == "settings_busy_job"
        with manager.budget_write():
            pass

        # Starting a series queue while one of its volumes is busy is refused with a code.
        with pytest.raises(StoreError) as q_busy:
            manager.start_series(series_id, [vol], vol, lambda _move: slow_job)
        assert _code(q_busy.value) == "queue_volume_busy"
    finally:
        release.set()
        wait_idle()

    # Once idle, settings_write succeeds.
    with manager.settings_write():
        pass

    # Starting a volume job while a series queue holds it raises series_queue_running.
    started.clear()
    release.clear()
    try:
        qid, created_q = manager.start_series(series_id, [vol], vol, lambda _move: slow_job)
        assert created_q is True and manager.running_series(series_id) == qid
        assert started.wait(timeout=3.0)
        assert manager.start_series(series_id, [vol], vol, lambda _move: slow_job) == (qid, False)
        with pytest.raises(StoreError) as held:
            manager.start_or_get(vol, "qa", slow_job)
        assert _code(held.value) == "series_queue_running"
    finally:
        release.set()
        wait_idle()


def test_checkpointed_job_waits_then_resumes_and_never_retries_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = Settings(data_dir=tmp_path).all_on("echo")
    errors: list[Exception] = [NetworkDownError("offline"), QuotaExhaustedError("quota")]
    waits: list[float | None] = []
    messages: list[str] = []

    class Clock(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(timeout)
            return self.is_set()

    def translate(*args: Any, **kwargs: Any) -> RunStats:
        if errors:
            raise errors.pop(0)
        return RunStats(segments_written=2)

    monkeypatch.setattr(services, "translate", translate)
    work = job_fn(settings, 1, "translate")

    def progress(frac: float, message: str) -> None:
        messages.append(message)

    assert work(progress, Clock()).data["written"] == 2
    assert waits == [30, 900]
    assert messages[0].startswith("chờ mạng · thử lại @") and messages[1].startswith(
        "chờ hạn mức · thử lại @"
    )
    errors.append(BudgetExceededError("cap"))
    with pytest.raises(BudgetExceededError):
        work(progress, Clock())
    assert waits == [30, 900]
    errors.append(NetworkDownError("offline"))
    stop = Clock()
    with pytest.raises(Cancelled):
        work(lambda _frac, _message: stop.set(), stop)


def test_checkpoint_job_waits_on_exhausted_scene_throttle(tmp_path: Path) -> None:
    from yomiflow.engines.translate.engine import Translator
    from yomiflow.infra.llm.errors import RateLimitError
    from yomiflow.infra.llm.mock import MockProvider
    from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy, StopSignal
    from yomiflow.interfaces.web.jobs.manager import resumable

    db, conn, vid = fixture_volume(tmp_path)
    signal = StopSignal()
    notices: list[str] = []

    def progress(done: float, message: str) -> None:
        if message.startswith("chờ hạn mức"):
            notices.append(message)
            signal.set()

    provider = MockProvider(replies=[RateLimitError("throttled", retry_after=10)] * 10)

    def work(report: Any, cancel: threading.Event) -> Outcome:
        runner = LLMRunner(provider, retry=RetryPolicy(attempts=1))
        Translator(db, runner=runner, model="m", cancel=cancel, concurrency=1).translate_volume(vid)
        return Outcome("done", "done")

    with pytest.raises(Cancelled):
        resumable(work)(progress, signal)
    assert len(notices) == 1
    assert len(provider.calls) == 1
    assert conn.execute("SELECT COUNT(*) FROM translation_attempt").fetchone()[0] == 0
