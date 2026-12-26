"""AI review that reads the whole volume: findings by line, resumable, never a write (ADR-0023)."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.engines.translate import reading, reviewer
from yomiflow.engines.translate.state import Cancelled
from yomiflow.infra.llm.errors import FatalProviderError, RefusalError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.kinds import job_fn
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import review as review_mod

Responder = Callable[[LLMRequest], str]
LINES = 50  # per chapter: two parts


def _volume(tmp_path: Path, chapters: int = 2) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "data", concurrency=2)
    settings.ensure_dirs()
    book = [
        Chapter(
            f"c{n}.xhtml",
            f"Part {n}",
            "".join(f"<p>The rain fell on street {n}-{i}.</p>" for i in range(1, LINES + 1)),
        )
        for n in range(1, chapters + 1)
    ]
    epub = build_epub(tmp_path / "book.epub", book)
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="Read")
        for seg in repo.list_segments(conn, volume_id=vol):
            _write(conn, seg.id, f"Mưa rơi trên phố số {seg.ordinal}.")
    return settings, vol


def _write(conn: Any, segment_id: int, text: str) -> None:
    with transaction(conn):
        repo.write_machine_translation(
            conn, segment_id=segment_id, text=text, origin="llm", model="m", cache_key=None
        )


def _asked(request: LLMRequest) -> list[int]:
    body = request.messages[-1].content.partition("## Các dòng cần soát")[2]
    return [int(n) for n in re.findall(r"^\[(\d+)\]$", body, re.MULTILINE)]


def _error(line: int, **changes: str) -> dict[str, object]:
    base: dict[str, object] = {
        "line": line,
        "kind": "meaning",
        "severity": "major",
        "quote": "trên phố",
        "fix": "Mưa rơi dưới phố.",
        "why": "sai chỗ",
    }
    return base | changes


def _answer(*errors: dict[str, object]) -> str:
    return json.dumps({"errors": list(errors)})


def _first_line_wrong(request: LLMRequest) -> str:
    return _answer(_error(_asked(request)[0]))


class Model:
    """Counts the parts it was asked for."""

    def __init__(self, responder: Responder) -> None:
        self.asked: list[list[int]] = []
        self._responder = responder
        self._lock = threading.Lock()

    def __call__(self, request: LLMRequest) -> str:
        with self._lock:
            self.asked.append(_asked(request))
        return self._responder(request)


def _read(settings: Settings, vol: int, model: Responder, **options: Any) -> reading.ReadResult:
    runner = LLMRunner(MockProvider(responder=model), budget=Budget(None))
    return reading.read_volume(settings.db_path, runner, "mock-model", vol, **options)


def _texts(settings: Settings, vol: int) -> dict[int, str]:
    with open_db(settings.db_path) as conn:
        ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
        return {i: t.text for i, t in repo.get_translations(conn, ids).items()}


def test_every_line_is_read_once_and_none_is_changed(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path)
    before = _texts(settings, vol)
    model = Model(_first_line_wrong)

    result = _read(settings, vol, model)

    assert sorted(map(len, model.asked)) == [LINES - 40, LINES - 40, 40, 40]
    assert (result.lines_read, result.lines_total) == (2 * LINES, 2 * LINES)
    assert [(f.chapter, f.severity) for f in result.findings] == [
        (1, "major"), (1, "major"), (2, "major"), (2, "major"),
    ]  # fmt: skip
    assert result.findings[0].suggestion == "Mưa rơi dưới phố."
    assert _texts(settings, vol) == before


def test_a_finding_must_quote_its_own_line(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)

    def model(request: LLMRequest) -> str:
        first, second, *_ = _asked(request)
        return _answer(
            _error(first, quote="tuyết rơi"),  # words the line does not have
            _error(999),  # a line that was not asked about
            _error(second, quote=""),
            _error(second, quote="MƯA  rơi"),
            _error(second, quote="phố", why="lần hai"),  # same line, same kind
        )

    result = _read(settings, vol, model)

    assert result.dropped == 6  # three in each of the two parts
    assert [f.quote for f in result.findings] == ["MƯA  rơi"] * 2


def test_a_second_run_reads_only_what_changed(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path)
    first = _read(settings, vol, _first_line_wrong)
    again = Model(_first_line_wrong)
    assert _read(settings, vol, again).findings == first.findings
    assert again.asked == []

    with open_db(settings.db_path) as conn:
        last = repo.list_segments(conn, volume_id=vol)[-1]
        _write(conn, last.id, "Tuyết rơi.")
    _read(settings, vol, again)
    assert again.asked == [list(range(last.ordinal - (LINES - 40) + 1, last.ordinal + 1))]

    _read(settings, vol, again, thinking="high")  # another effort is another reading
    assert len(again.asked) == 5


def test_a_part_without_an_answer_is_not_counted_and_is_asked_again(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path)

    def refusing(request: LLMRequest) -> str:
        if "Part 2" in request.messages[-1].content and _asked(request)[0] > 1:
            raise RefusalError("no")
        return _answer()

    partial = _read(settings, vol, refusing)
    assert not partial.complete
    assert 0 < partial.lines_read < partial.lines_total

    model = Model(lambda _r: _answer())
    assert _read(settings, vol, model).complete
    assert len(model.asked) == 1


def test_a_fatal_error_stops_the_other_parts_but_keeps_the_answers(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 4)

    def model(request: LLMRequest) -> str:
        if "Part 1" not in request.messages[-1].content:
            raise FatalProviderError("quota")
        return _answer()

    asked = Model(model)
    with pytest.raises(FatalProviderError):
        _read(settings, vol, asked, concurrency=1)
    assert len(asked.asked) == 3  # two parts of chapter 1, then the one that failed

    rest = Model(lambda _r: _answer())
    assert _read(settings, vol, rest).complete
    assert len(rest.asked) == 6


def test_stop_ends_the_reading(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path)
    cancel = threading.Event()

    def model(_request: LLMRequest) -> str:
        cancel.set()
        return _answer()

    asked = Model(model)
    with pytest.raises(Cancelled):
        _read(settings, vol, asked, cancel=cancel)
    assert len(asked.asked) == 1


def test_words_are_matched_whole_and_without_markup() -> None:
    assert not reading.quoted_in("anh", "Thanh kiếm gãy.")
    assert reading.quoted_in("“anh”", "Thế anh <t1>đi</t1> đâu?")
    assert reading.quoted_in("anh đi đâu?", "Thế anh <t1>đi</t1> đâu?")
    assert reading.quoted_in("Tom & Jerry", "Phim Tom &amp; Jerry.")


def test_an_answer_without_a_list_is_not_a_clean_volume(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)
    result = _read(settings, vol, lambda _r: json.dumps({"findings": []}))
    assert (result.lines_read, result.complete) == (0, False)


def test_two_chapters_with_the_same_text_keep_their_own_lines(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    same = [Chapter(f"c{n}.xhtml", "Interlude", "<p>Rain.</p>") for n in (1, 2)]
    with open_db(settings.db_path) as conn:
        epub = build_epub(tmp_path / "b.epub", same)
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="Same")
        for seg in repo.list_segments(conn, volume_id=vol):
            _write(conn, seg.id, "Mưa trên phố.")
    result = _read(settings, vol, _first_line_wrong)
    assert [f.chapter for f in result.findings] == [1, 2]


def test_reading_gives_up_when_the_model_answers_nothing(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 6)

    def dead(_request: LLMRequest) -> str:
        raise RefusalError("no")

    model = Model(dead)
    result = _read(settings, vol, model, concurrency=1)
    assert len(model.asked) == reading.FAILED_IN_A_ROW < 12
    assert result.lines_read == 0


def test_ctrl_c_and_a_full_disk_send_no_further_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol = _volume(tmp_path, 4)
    stopped: list[bool] = []
    monkeypatch.setattr(LLMRunner, "stop_calls", lambda _self: stopped.append(True))

    def interrupted(*_a: object, **_k: object) -> None:
        raise KeyboardInterrupt

    model = Model(lambda _r: _answer())
    with monkeypatch.context() as patch:
        patch.setattr(reading, "wait", interrupted)
        with pytest.raises(KeyboardInterrupt):
            _read(settings, vol, model, concurrency=1)
    assert stopped == [True]
    assert len(model.asked) < 8

    def full(*_a: object, **_k: object) -> None:
        raise sqlite3.OperationalError("disk is full")

    asked = Model(lambda _r: _answer())
    monkeypatch.setattr(repo, "add_event", full)
    with pytest.raises(sqlite3.OperationalError):
        _read(settings, vol, asked, thinking="low", concurrency=1)
    assert len(asked.asked) == 1


# ---------------------------------------------------------------- the review around it
def _review(settings: Settings, vol: int, model: Responder, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(
        review_mod,
        "make_runner",
        lambda *_a, **_k: LLMRunner(MockProvider(responder=model), budget=Budget(None)),
    )
    return services.auto_review(settings, vol, run_editor=False, auto_cycle=True)


def test_the_report_counts_errors_instead_of_scoring(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol = _volume(tmp_path)
    settings.review_depth = "whole"
    model = Model(_first_line_wrong)
    report = _review(settings, vol, model, monkeypatch)

    assert len(model.asked) == 4  # no sample was scored beside it
    assert (report.overall_score, report.style_score, report.chapters) == (None, None, [])
    assert report.read.count("major") == 4
    assert report.verdict == "needs_attention"  # 4 in 100 lines
    assert review_mod.auto_cycle_current(settings, vol)

    monkeypatch.setattr(services, "auto_review", lambda *_a, **_k: report)
    out = job_fn(settings, vol, "auto-review")(lambda _f, _m: None, threading.Event())
    assert out.code == "auto_review_read"
    assert {"major": 4, "minor": 0, "read": 100, "lines": 100}.items() <= out.data.items()


def test_a_sample_is_what_an_untouched_setting_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol = _volume(tmp_path, 1)
    scores = {"terminology_score": 90, "consistency_score": 90, "style_score": 90}
    report = _review(settings, vol, lambda _r: json.dumps(scores), monkeypatch)
    assert (report.overall_score, report.read) == (90, None)


def test_a_volume_read_in_part_is_not_done(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings, vol = _volume(tmp_path)
    settings.review_depth = "whole"

    def refusing(request: LLMRequest) -> str:
        if "Part 2" in request.messages[-1].content:
            raise RefusalError("no")
        return _answer()

    report = _review(settings, vol, refusing, monkeypatch)
    assert report.verdict == "needs_attention"  # half of it was read
    assert not review_mod.auto_cycle_current(settings, vol)

    clean = _review(settings, vol, lambda _r: _answer(), monkeypatch)
    assert clean.verdict == "ready"
    assert review_mod.auto_cycle_current(settings, vol)


def test_the_shown_report_leaves_out_lines_changed_since(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path)
    result = _read(settings, vol, _first_line_wrong)
    runner = LLMRunner(MockProvider(responder=_first_line_wrong), budget=Budget(None))
    reviewer.audit_volume_quality(settings.db_path, runner, "mock-model", vol, read=result)
    changed, locked, *_ = (f.segment_id for f in result.findings)
    with open_db(settings.db_path) as conn:
        _write(conn, changed, "Mưa rơi dưới phố.")
    services.edit_segment(settings, locked, "Mưa rơi trên phố, tôi muốn thế.")

    report = services.last_review_report(settings, vol).report
    assert report is not None and report.read is not None
    assert len(report.read.findings) == 2
    assert report.read.closed == 2


def _reported(
    settings: Settings, vol: int, **changes: str
) -> tuple[TestClient, list[dict[str, Any]]]:
    """A stored whole read with one finding for each part, as the app gets it."""
    settings.ensure_dirs()

    def answer(request: LLMRequest) -> str:
        return _answer(_error(_asked(request)[0], **changes))

    runner = LLMRunner(MockProvider(responder=answer), budget=Budget(None))
    result = _read(settings, vol, answer)
    reviewer.audit_volume_quality(settings.db_path, runner, "mock-model", vol, read=result)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    report = client.get(f"/api/v1/volumes/{vol}/review-report").json()["report"]
    return client, report["read"]["findings"]


def _body(finding: dict[str, Any]) -> dict[str, Any]:
    return {k: finding[k] for k in ("segment_id", "kind", "line_hash")}


def test_the_reader_takes_a_suggested_line(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)
    client, (first, second) = _reported(settings, vol, fix="Mưa rơi khắp phố.")
    before = _texts(settings, vol)
    assert first["current"] == before[first["segment_id"]]
    url = f"/api/v1/volumes/{vol}/review-report/apply"
    saved = client.post(url, json=_body(first))
    assert saved.status_code == 200
    line = saved.json()["translation"]
    assert line["text"] == "Mưa rơi khắp phố." and line["human_locked"]
    changed = {i for i, text in _texts(settings, vol).items() if text != before[i]}
    assert changed == {first["segment_id"]}
    report = client.get(f"/api/v1/volumes/{vol}/review-report").json()["report"]
    assert [f["segment_id"] for f in report["read"]["findings"]] == [second["segment_id"]]


def test_a_suggestion_never_replaces_a_line_changed_since(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)
    client, (first, second) = _reported(settings, vol, fix="Mưa rơi khắp phố.")
    with open_db(settings.db_path) as conn:
        _write(conn, first["segment_id"], "Mưa rơi dưới phố.")
    services.edit_segment(settings, second["segment_id"], "Mưa, theo ý tôi.")
    before = _texts(settings, vol)
    for finding in (first, second):
        said = client.post(f"/api/v1/volumes/{vol}/review-report/apply", json=_body(finding))
        assert said.status_code == 409 and "review_line_changed" in said.text
    assert _texts(settings, vol) == before


@pytest.mark.parametrize("fix", ["Mưa <t1>rơi</t1>.", ""])
def test_a_suggestion_the_book_cannot_take_is_refused(tmp_path: Path, fix: str) -> None:
    settings, vol = _volume(tmp_path, 1)
    client, (first, _) = _reported(settings, vol, fix=fix)
    before = _texts(settings, vol)
    said = client.post(f"/api/v1/volumes/{vol}/review-report/apply", json=_body(first))
    assert said.status_code == 422
    assert _texts(settings, vol) == before


def test_nothing_is_said_about_a_line_the_reader_locked(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)
    with open_db(settings.db_path) as conn:
        first = repo.list_segments(conn, volume_id=vol)[0]
    services.edit_segment(settings, first.id, "Mưa rơi trên phố, tôi muốn thế.")
    result = _read(settings, vol, _first_line_wrong)
    assert first.id not in {f.segment_id for f in result.findings}
    assert (len(result.findings), result.closed) == (1, 0)


def test_a_line_edited_while_it_was_read_asks_for_another_cycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol = _volume(tmp_path, 1)
    settings.review_depth = "whole"
    with open_db(settings.db_path) as conn:
        first = repo.list_segments(conn, volume_id=vol)[0]

    def edited_meanwhile(_request: LLMRequest) -> str:
        with open_db(settings.db_path) as conn:
            _write(conn, first.id, "Bão.")
        return _answer()

    _review(settings, vol, edited_meanwhile, monkeypatch)
    assert not review_mod.auto_cycle_current(settings, vol)


def test_a_cycle_goes_on_with_the_reading_alone_and_ends_when_a_part_stays_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol = _volume(tmp_path)
    settings.review_depth = "whole"
    resolved: list[int] = []

    def resolve(*_a: object, **_k: object) -> tuple[list[object], int, int]:
        resolved.append(1)
        return [], 0, 1

    monkeypatch.setattr(reviewer, "resolve_open_issues", resolve)

    def refusing(request: LLMRequest) -> str:
        if "Part 2" in request.messages[-1].content and _asked(request)[0] > 1:
            raise RefusalError("no")
        return _first_line_wrong(request)

    first = _review(settings, vol, refusing, monkeypatch)
    assert (len(resolved), first.rounds_run) == (1, 1)
    assert not review_mod.auto_cycle_current(settings, vol)

    model = Model(refusing)
    again = _review(settings, vol, model, monkeypatch)
    assert (len(model.asked), len(resolved)) == (1, 1)  # neither read nor resolved twice
    assert (again.rounds_run, again.read.stuck, again.read.complete) == (1, True, False)
    assert again.unseen == 3 + 1  # the refused part is one more place to look
    assert review_mod.auto_cycle_current(settings, vol)
