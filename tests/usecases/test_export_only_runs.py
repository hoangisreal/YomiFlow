"""When only the EPUB is left to write, no key, model or budget may stand in the way; whatever still
needs a model is checked as before."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.kinds import job_fn, start_checked
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.jobs.series import start_series_queue
from yomiflow.shared.errors import code_of
from yomiflow.usecases import pipeline, planning, services
from yomiflow.usecases.config import Settings


@pytest.fixture
def series(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, int, list[int]]:
    """Two volumes, finished by a model whose key is gone since; the books are not there."""
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    vids = []
    for n in (1, 2):
        chapter = Chapter("c.xhtml", f"C{n}", SCENE_BREAK_BODY + f"<p>Line of book {n}.</p>")
        epub = build_epub(tmp_path / f"{n}.epub", [chapter], title=f"B{n}")
        vids.append(services.import_book(settings, epub, series="S", volume=n).volume_id)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, vids[0]).series_id
    pipeline.run_auto_queue(settings, sid)
    for book in settings.out_dir.iterdir():
        book.unlink()
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE translation SET model = 'deepseek-flash'")
        conn.commit()

    def called(*_a: object, **_k: object) -> None:
        raise AssertionError("a model was called")

    monkeypatch.setattr(LLMRunner, "complete", called)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    return settings.all_on("deepseek", "deepseek-flash"), sid, vids


def _books(settings: Settings) -> int:
    return len(list(settings.out_dir.glob("*.epub")))


def _spend(settings: Settings, vid: int, usd: float) -> None:
    with open_db(settings.db_path) as conn:
        repo.record_llm_call(
            conn, volume_id=vid, purpose="p", provider="p", model="m", cost_usd=usd
        )
        conn.commit()


def _needs_review(settings: Settings, vid: int) -> None:
    """A line rewritten by hand: the automatic run has its review to do again."""
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0]
        repo.set_human_translation(conn, segment_id=line.id, text="Câu sửa tay.")


def _ended(settings: Settings, job: int) -> str:
    for _ in range(400):
        with open_db(settings.db_path) as conn:
            status = repo.get_job(conn, job).status
        if status not in ("pending", "running"):
            return status
        time.sleep(0.05)
    raise AssertionError("the job did not end")


def test_one_volume_gets_its_book_without_a_key(series: tuple[Settings, int, list[int]]) -> None:
    settings, _sid, (vid, _other) = series
    plan = planning.plan(settings, vid, mode="auto")
    assert (plan.export_only, plan.ready, plan.not_ready, plan.high_usd) == (True, True, [], 0)
    assert not planning.plan(settings, vid).export_only  # step by step has no such run
    manager = JobManager(settings.db_path)
    job, _new = start_checked(manager, settings, vid, "auto")
    assert _ended(settings, job) == "done"
    assert _books(settings) == 1
    # The volume is finished now, its book is there: asked for again, the book is all there is.
    plan = planning.plan(settings, vid, mode="auto")
    assert (plan.export_only, plan.ready, plan.high_usd, plan.high_minutes) == (True, True, 0, 0)
    job, _new = start_checked(manager, settings, vid, "auto")
    assert _ended(settings, job) == "done"
    _needs_review(settings, vid)
    assert not planning.plan(settings, vid, mode="auto").export_only


def test_starting_over_is_never_taken_for_writing_the_book(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, _sid, (vid, _other) = series
    plan = planning.plan(settings, vid, mode="auto", start_over="keep")
    assert not plan.export_only and not plan.ready
    with pytest.raises(services.ModelNotReadyError):
        start_checked(JobManager(settings.db_path), settings, vid, "auto", start_over="keep")


def test_a_volume_to_be_read_again_is_not_finished(tmp_path: Path) -> None:
    """Every line is the reader's own, so starting over leaves only the reading ahead to do."""
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "1.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    vid = services.import_book(settings, epub, series="S", volume=1).volume_id
    pipeline.run_auto(settings, vid)
    with open_db(settings.db_path) as conn:
        for line in repo.list_segments(conn, volume_id=vid):
            repo.set_human_translation(conn, segment_id=line.id, text="Câu của tôi.")
    pipeline.run_auto(settings, vid)
    assert services.models_done(settings, vid)
    services.start_over(settings.all_on("deepseek", "deepseek-flash"), vid, "reread")
    assert not services.models_done(settings, vid)
    assert pipeline.run_auto(settings, vid).steps_done == list(pipeline.AUTO_STEPS)
    assert services.models_done(settings, vid)


def test_a_line_changed_since_the_question_does_not_turn_it_into_a_paid_run(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, _sid, (vid, _other) = series
    run = job_fn(settings, vid, "auto", export_only=True)
    _needs_review(settings, vid)
    with pytest.raises(StoreError) as refused:
        run(lambda _f, _m: None, threading.Event())
    assert (code_of(refused.value) or ("",))[0] == "export_only_changed"
    assert _books(settings) == 0


def test_a_series_gets_its_books_with_no_key_and_no_budget_left(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, sid, vids = series
    _spend(settings, vids[0], 9.0)
    plan = planning.queue_plan(settings, sid, mode="auto")
    assert (plan.volumes, plan.export_only) == (vids, 2)
    assert (plan.ready, plan.not_ready, plan.high_usd) == (True, [], 0)
    manager = JobManager(settings.db_path)
    job, _new = start_series_queue(manager, settings, sid, 5.0, "auto")
    assert _ended(settings, job) == "done"
    assert _books(settings) == 2


def test_the_volume_that_needs_a_model_is_checked_as_before(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, sid, (first, second) = series
    _needs_review(settings, second)
    plan = planning.queue_plan(settings, sid, mode="auto")
    assert (plan.volumes, plan.export_only, plan.ready) == ([first, second], 1, False)
    with pytest.raises(services.ModelNotReadyError):
        start_series_queue(JobManager(settings.db_path), settings, sid, None, "auto")
    # The series budget is used up: the free book is written, the paid volume stops the queue.
    _spend(settings, first, 9.0)
    result = pipeline.run_auto_queue(settings, sid, series_budget_usd=5.0)
    assert (result.translated, result.failed) == ([first], second)
    assert (code_of(result.cause or Exception()) or ("",))[0] == "series_budget_exceeded"
    assert _books(settings) == 1


def test_a_volume_changed_while_the_series_is_written_is_not_paid_for(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, sid, (first, second) = series
    free = planning.without_models(settings, [first, second], mode="auto")
    assert free == {first, second}

    def on_step(vid: int, _step: services.QueueStep) -> None:
        if vid == first:
            _needs_review(settings, second)

    result = pipeline.run_auto_queue(settings, sid, export_only=free, on_step=on_step)
    assert (result.translated, result.failed) == ([first], second)
    assert (code_of(result.cause or Exception()) or ("",))[0] == "export_only_changed"


def test_a_line_changed_while_the_book_is_written_is_not_paid_for(
    series: tuple[Settings, int, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, _sid, (vid, _other) = series
    checked = services.qa

    def edited_meanwhile(settings: Settings, volume_id: int) -> object:
        _needs_review(settings, volume_id)
        return checked(settings, volume_id)

    monkeypatch.setattr(services, "qa", edited_meanwhile)
    # ``series`` makes any model call fail. The book is what was asked for; the review is not.
    assert pipeline.run_auto(settings, vid, export_only=True).file
    assert _books(settings) == 1
    assert not services.models_done(settings, vid)  # asked about, with its price, the next time


def test_a_change_between_the_question_and_the_answer_is_refused(
    series: tuple[Settings, int, list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, sid, (_first, second) = series
    monkeypatch.setenv("DEEPSEEK_API_KEY", "k")  # nothing but the promise stops the run
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    queue = f"/api/v1/series/{sid}/queue"
    assert client.get(f"{queue}/plan?mode=auto").json()["export_only"] == 2
    _needs_review(settings, second)
    res = client.post(queue, json={"mode": "auto", "export_only": True})
    assert (res.status_code, res.json()["code"]) == (409, "export_only_changed")
    assert _books(settings) == 0


def test_a_series_with_only_books_left_starts_as_told(
    series: tuple[Settings, int, list[int]],
) -> None:
    settings, sid, _volumes = series
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    res = client.post(f"/api/v1/series/{sid}/queue", json={"mode": "auto", "export_only": True})
    assert res.status_code == 200, res.text
    assert _ended(settings, res.json()["job_id"]) == "done"
    assert _books(settings) == 2
