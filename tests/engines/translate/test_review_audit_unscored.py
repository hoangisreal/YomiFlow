"""AI review: a chapter the model did not score is never given a made-up score (ADR-0023)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.engines.translate import reviewer
from yomiflow.infra.llm.errors import RefusalError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.interfaces.web.jobs.kinds import job_fn
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

SCORES = {"terminology_score": 90, "consistency_score": 90, "style_score": 90, "note": "ổn"}


def _volume(tmp_path: Path, chapters: int) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [
            Chapter(f"c{n}.xhtml", f"Part {n:02d}", f"<p>The rain fell on street {n}.</p>")
            for n in range(1, chapters + 1)
        ],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="Audit")
        with transaction(conn):
            for seg in repo.list_segments(conn, volume_id=vol):
                repo.write_machine_translation(
                    conn,
                    segment_id=seg.id,
                    text="Mưa rơi trên phố.",
                    origin="llm",
                    model="m",
                    cache_key=None,
                )
    return settings, vol


def _failing(*parts: int) -> Callable[[LLMRequest], str]:
    def responder(request: LLMRequest) -> str:
        if any(f"Part {n:02d}" in request.messages[-1].content for n in parts):
            raise RefusalError("no")
        return json.dumps(SCORES)

    return responder


def _audit(
    settings: Settings, vol: int, responder: Callable[[LLMRequest], str]
) -> reviewer.AuditReport:
    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(None))
    return reviewer.audit_volume_quality(settings.db_path, runner, "mock-model", vol)


def test_no_chapter_scored_means_no_score_and_not_ready(tmp_path: Path) -> None:
    # Every audit call failed, and the report said 92/100 "ready" under the model's name.
    settings, vol = _volume(tmp_path, 2)
    report = _audit(settings, vol, _failing(1, 2))
    assert (report.overall_score, report.verdict) == (None, "needs_attention")
    assert (report.terminology_score, report.consistency_score, report.style_score) == (None,) * 3
    assert report.chapters_unscored == 2
    assert [c.overall_score for c in report.chapters] == [None, None]
    loaded = services.last_review_report(settings, vol).report
    assert loaded == report


@pytest.mark.parametrize(
    ("failing", "verdict"),
    [((1,), "ready"), ((1, 2), "minor_review"), ((1, 2, 3), "needs_attention")],
)
def test_unscored_chapters_stay_out_of_the_average_and_hold_back_ready(
    tmp_path: Path, failing: tuple[int, ...], verdict: str
) -> None:
    # "ready" needs 4 of 5 chapters scored, "minor_review" half of them.
    settings, vol = _volume(tmp_path, 5)
    report = _audit(settings, vol, _failing(*failing))
    assert report.overall_score == 90  # not mixed with the computed 92
    assert (report.chapters_unscored, report.verdict) == (len(failing), verdict)
    assert [c.ordinal for c in report.chapters if c.overall_score is None] == list(failing)


def test_reports_stored_before_the_change_still_load(tmp_path: Path) -> None:
    settings, vol = _volume(tmp_path, 1)
    scores = {
        "terminology_score": 92,
        "consistency_score": 92,
        "style_score": 92,
        "overall_score": 92,
    }
    old = {
        "volume_id": vol,
        "model": "m",
        "ran_at": "2026-12-21T00:00:00+00:00",
        **scores,
        "verdict": "ready",
        "chapters": [{"chapter_id": 1, "ordinal": 1, "title": "One", **scores}],
    }
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.add_event(conn, volume_id=vol, kind=reviewer.AUDIT_EVENT, payload=old)
    report = services.last_review_report(settings, vol).report
    assert report is not None
    assert (report.overall_score, report.chapters_unscored) == (92, 0)


@pytest.mark.parametrize(
    ("failing", "code", "data"),
    [
        ((), "auto_review", {"score": 90}),
        ((1,), "auto_review_partial", {"score": 90, "unscored": 1}),
        ((1, 2), "auto_review_unscored", {"unscored": 2}),
    ],
)
def test_the_job_says_when_chapters_were_not_scored(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failing: tuple[int, ...],
    code: str,
    data: dict[str, int],
) -> None:
    settings, vol = _volume(tmp_path, 2)
    report = _audit(settings, vol, _failing(*failing))
    monkeypatch.setattr(services, "auto_review", lambda *_a, **_k: report)
    out = job_fn(settings, vol, "auto-review")(lambda _f, _m: None, threading.Event())
    assert out.code == code
    assert data.items() <= out.data.items()
    assert "None" not in out.message and None not in out.data.values()


@pytest.mark.parametrize(
    ("thinking", "cap", "expected"),
    [
        ("off", 16_000, 4_000),
        ("low", 16_000, 12_000),
        ("high", 16_000, 16_000),
        ("low", 9_000, 9_000),
    ],
)
def test_review_replies_leave_room_for_reasoning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, thinking: str, cap: int, expected: int
) -> None:
    # Reasoning counts against the cap: 4,000 tokens were used up before the answer started.
    settings, vol = _volume(tmp_path, 1)
    settings = settings.model_copy(update={"thinking": thinking, "max_output_tokens": cap})
    mock = MockProvider(responder=_failing())
    monkeypatch.setattr(
        services.review, "make_runner", lambda *_a, **_k: LLMRunner(mock, budget=Budget(None))
    )
    services.auto_review(settings, vol, run_editor=False, resolve_issues=False)
    assert [c.max_output_tokens for c in mock.calls] == [expected]


@pytest.mark.parametrize("entry", ["auto_review", "resolve_issues"])
def test_resolve_replies_leave_room_for_reasoning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    settings, vol = _volume(tmp_path, 1)
    settings = settings.model_copy(update={"thinking": "low"})
    caps: list[int] = []

    def resolve(*_a: object, max_output_tokens: int, **_k: object) -> tuple[list[object], int, int]:
        caps.append(max_output_tokens)
        return [], 0, 0

    monkeypatch.setattr(reviewer, "resolve_open_issues", resolve)
    monkeypatch.setattr(
        services.review,
        "make_runner",
        lambda *_a, **_k: LLMRunner(MockProvider(responder=_failing()), budget=Budget(None)),
    )
    if entry == "auto_review":
        services.auto_review(settings, vol, run_editor=False)
    else:
        services.resolve_issues(settings, vol)
    assert caps == [16_000]
