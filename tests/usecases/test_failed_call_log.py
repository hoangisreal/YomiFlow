"""A failed model call leaves enough behind to fix it: a coded row with its scene, the reply that
could not be used (in the database only), and a job that names the step and the model."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.errors import (
    FailedCall,
    FatalProviderError,
    RefusalError,
    call_of,
    http_error,
)
from yomiflow.infra.llm.jsonout import BadJSONError, ask_json
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy, call_place
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.repo.calls import BAD_REPLIES_KEEP
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, error_data
from yomiflow.usecases.services.runners import _Recorder

REQ = LLMRequest(model="m1", messages=(Message(role="user", content="x"),))


def _runner(db: Path, vol: int, mock: MockProvider, prefix: str = "") -> LLMRunner:
    recorder = _Recorder(db, vol)
    return LLMRunner(
        mock,
        retry=RetryPolicy(sleep=lambda _: None),
        recorder=recorder,
        on_bad_reply=recorder.bad_reply,
        purpose_prefix=prefix,
    )


def _calls(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM llm_call ORDER BY id")]


def test_a_failed_call_is_stored_with_its_code_reason_and_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    err = http_error("openrouter", 403, "Key limit exceeded")
    with pytest.raises(type(err)), call_place(4, 9):
        _runner(db, vol, MockProvider([err])).complete(REQ, purpose="translate.scene")
    [row] = _calls(conn)
    assert (row["error"], row["error_code"]) == ("AccountError", "llm_http_403")
    assert "HTTP 403" in row["error_detail"] and "Key limit exceeded" in row["error_detail"]
    assert (row["attempts"], row["chapter_id"], row["scene_id"]) == (1, 4, 9)
    assert err.call == FailedCall("mock", "m1", "translate.scene", 1)


def test_translation_calls_name_their_chapter_and_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    runner = _runner(db, vol, MockProvider(responder=translator_responder))
    Translator(db, runner=runner, model="m", concurrency=2).translate_volume(vol)
    scenes = {
        (ch.id, sc.id)
        for ch in repo.list_chapters(conn, vol)
        for sc in repo.list_scenes(conn, chapter_id=ch.id)
    }
    placed = {(r["chapter_id"], r["scene_id"]) for r in _calls(conn)}
    assert placed and placed <= scenes


def test_a_reply_with_missing_lines_is_kept_for_reading(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    cut: list[str] = []

    def one_line_short(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if not cut and reply.count("\n") > 1:
            cut.append(reply.rstrip().rsplit("\n", 1)[0])
            return cut[0]
        return reply

    runner = _runner(db, vol, MockProvider(responder=one_line_short))
    Translator(db, runner=runner, model="m", concurrency=1).translate_volume(vol)
    [bad] = repo.list_bad_replies(conn, vol)
    assert bad.reply == cut[0] and bad.problem.startswith("[")
    assert (bad.purpose, bad.model) == ("translate.scene", "m")
    assert bad.scene_id is not None and bad.chapter_id is not None


def test_a_reply_that_cannot_be_kept_costs_no_translated_line(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def broken(_bad: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    first: list[int] = []

    def one_line_short(request: LLMRequest) -> str:
        reply = translator_responder(request)
        first.append(1)
        return reply.rstrip().rsplit("\n", 1)[0] if len(first) == 1 else reply

    runner = LLMRunner(MockProvider(responder=one_line_short), on_bad_reply=broken)
    stats = Translator(db, runner=runner, model="m", concurrency=1).translate_volume(vol)
    assert stats.segments_failed == 0
    segs = repo.list_segments(conn, volume_id=vol)
    assert len(repo.get_translations(conn, [s.id for s in segs])) == len(segs)


def test_the_fallback_running_dry_in_a_repair_keeps_its_model_and_code(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def refuse(_request: LLMRequest) -> str:
        raise RefusalError("no")

    calls: list[int] = []

    def dry(request: LLMRequest) -> str:
        calls.append(1)
        if len(calls) > 1:
            raise http_error("backup", 402)
        return translator_responder(request).rstrip().rsplit("\n", 1)[0]

    backup = _runner(db, vol, MockProvider(responder=dry))
    runner = _runner(db, vol, MockProvider(responder=refuse))
    engine = Translator(db, runner=runner, model="m", concurrency=1, fallback=(backup, "g"))
    with pytest.raises(FatalProviderError) as err:
        engine.translate_volume(vol)
    call = call_of(err.value)
    assert call is not None and (call.model, call.purpose) == ("g", "translate.repair")


class _Answer(BaseModel):
    ok: bool


def test_a_reply_with_half_a_character_is_kept_and_repaired(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    runner = _runner(db, vol, MockProvider(['{"ok": "\ud83d"}', '{"ok": true}']))
    got = ask_json(runner, model="m", system="s", user="u", schema=_Answer, purpose="review.audit")
    assert got.ok and [b.reply for b in repo.list_bad_replies(conn, vol)] == ['{"ok": "?"}']


def test_invalid_json_is_kept_but_its_text_stays_out_of_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    reply = '{"ok": "một câu của sách"}'
    runner = _runner(db, vol, MockProvider([reply, reply]), prefix="compare.")
    with caplog.at_level(logging.INFO), pytest.raises(BadJSONError) as err:
        ask_json(runner, model="m", system="s", user="u", schema=_Answer, purpose="review.audit")
    kept = repo.list_bad_replies(conn, vol)
    assert [b.reply for b in kept] == [reply, reply]
    assert kept[0].purpose == "compare.review.audit" and kept[0].problem.startswith("ok: ")
    assert "câu của sách" not in caplog.text + str(err.value)
    assert err.value.call == FailedCall("mock", "m", "compare.review.audit", 2)
    assert error_data(err.value, "x")["at_step"] == "compare"
    assert {r["purpose"] for r in _calls(conn)} == {"compare.review.audit"}


def test_only_the_newest_bad_replies_of_a_volume_are_kept(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    runner = _runner(db, vol, MockProvider([]))
    _runner(db, vol, MockProvider([])).keep_bad_reply("p", "m", "x", " \n")  # nothing said
    for n in range(BAD_REPLIES_KEEP + 5):
        runner.keep_bad_reply("p", "m", "x", f"r{n}")
    kept = repo.list_bad_replies(conn, vol, limit=1000)
    assert len(kept) == BAD_REPLIES_KEEP
    assert (kept[0].reply, kept[-1].reply) == (f"r{BAD_REPLIES_KEEP + 4}", "r5")


def _run_job(db: Path, vol: int, work: Any) -> repo.JobRow:
    manager = JobManager(db)
    try:
        job_id = manager.start(vol, "qa", work)
        for _ in range(300):
            if manager.running(vol) is None:
                break
            time.sleep(0.01)
        assert manager.running(vol) is None
        with open_db(db) as conn:
            return repo.get_job(conn, job_id)
    finally:
        manager.close()


def test_a_failed_job_names_the_step_and_the_model(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def work(_progress: Any, _cancel: threading.Event) -> Outcome:
        runner = _runner(db, vol, MockProvider([http_error("openrouter", 402)]))
        runner.complete(REQ, purpose="translate.review")
        raise AssertionError("the call fails")

    with caplog.at_level(logging.INFO):
        job = _run_job(db, vol, work)
    assert (job.status, job.outcome) == ("failed", "llm_error")
    assert job.outcome_data["error_code"] == "llm_http_402"
    assert (job.outcome_data["at_step"], job.outcome_data["at_model"]) == ("refine", "mock:m1")
    assert f"việc {job.id} bắt đầu: qa, tập {vol}" in caplog.text
    assert f"việc {job.id} kết thúc" in caplog.text and "at_model=mock:m1" in caplog.text


def test_a_job_that_hits_a_bug_says_where_its_traceback_is(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def work(_progress: Any, _cancel: threading.Event) -> Outcome:
        raise KeyError("boom")

    job = _run_job(db, vol, work)
    assert job.outcome_data["error_code"] == "internal_error"
    assert str(job.outcome_data["ref"]) in caplog.text and "Traceback" in caplog.text


def test_a_job_that_fails_a_check_does_not_quote_the_book(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def work(_progress: Any, _cancel: threading.Event) -> Outcome:
        _Answer.model_validate({"ok": "một câu của sách"})
        raise AssertionError("the check fails")

    job = _run_job(db, vol, work)
    assert job.outcome_data["reason"] == "ValidationError"
    assert "của sách" not in job.message + str(job.outcome_data)
