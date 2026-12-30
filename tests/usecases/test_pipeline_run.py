"""One-button pipeline: plan, ordered steps, stop for character review."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import pipeline, planning, services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.estimate import Estimate, ReasoningStep, read_cost, reasoning_cost
from yomiflow.usecases.library.importing import import_epub


def _volume(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    return settings, vid


def _every_line_written(conn: sqlite3.Connection, vid: int) -> bool:
    """Every line holds text; with the echo double it is not "translated" (status)."""
    ids = [s.id for s in repo.list_segments(conn, volume_id=vid)]
    return bool(ids) and len(repo.get_translations(conn, ids)) == len(ids)


def test_plan_then_run_every_step_in_order(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    plan = planning.plan(settings, vid)
    assert plan.needs_prescan and plan.spent_usd == 0 and plan.model.startswith("echo:")
    assert plan.low_minutes <= plan.high_minutes
    seen: list[str] = []
    result = pipeline.run(settings, vid, progress=lambda _f, msg: seen.append(msg))
    assert result.steps_done == list(planning.STEPS) and not result.stopped_for_review
    # "n/total Step: detail" lets the page draw the step list from the job message.
    steps = [m.split(":")[0] for m in seen if m.endswith("bắt đầu")]
    assert steps == [
        "1/5 Đọc trước",
        "2/5 Dịch",
        "3/5 Soát xưng hô",
        "4/5 Biên tập lại",
        "5/5 Soát lỗi",
    ]
    with open_db(settings.db_path) as conn:
        assert _every_line_written(conn, vid) and repo.bible_approved(conn, vid)
    assert not planning.plan(settings, vid).needs_prescan
    costs = {c.step for c in planning.step_costs(settings, vid)}
    assert {"prescan", "translate", "refine"} <= costs <= {*planning.STEPS, "redo"}


def _calls(settings: Settings) -> int:
    with open_db(settings.db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0])


def test_a_second_run_pays_for_nothing(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    pipeline.run(settings, vid)
    before = _calls(settings)
    pipeline.run(settings, vid)
    assert _calls(settings) == before


def test_stop_between_steps_is_a_cancel_not_done(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    cancel = threading.Event()

    def progress(_f: float, msg: str) -> None:
        if msg.startswith("2/5") and msg.endswith("xong"):
            cancel.set()  # pressed while step 2 finished its last check

    with pytest.raises(Cancelled):
        pipeline.run(settings, vid, progress=progress, cancel=cancel)


def test_plan_prices_fix_and_refine_on_a_translated_volume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    services.translate(settings, vid)
    services.prescan(settings, vid)
    # echo has no price: give the per-token cost a value to see what is counted.
    monkeypatch.setattr(planning, "translate_cost", lambda _s, _m, tokens, **_k: tokens / 1000)
    est = services.estimate(settings, vid)
    monkeypatch.setattr(
        services, "estimate", lambda _s, _v, **_kw: est.model_copy(update={"phase2_usd": 0.0})
    )
    plan = planning.plan(settings, vid)
    assert not plan.needs_prescan
    whole = est.source_tokens / 1000 * (planning.FIX_RATIO + planning.REFINE_RATIO)
    assert plan.low_usd == pytest.approx(whole * planning.RANGE[0]) and plan.high_usd


def test_plan_prices_reading_every_line_apart_from_a_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    settings, _, (vid, *_) = _small_series(tmp_path, books=1)
    settings.review = settings.translate
    sample = planning.plan(settings, vid, mode="auto")
    settings.review_depth = "whole"
    whole = planning.plan(settings, vid, mode="auto")

    tokens = services.estimate(settings, vid).source_tokens
    read = read_cost(settings, settings.translate, tokens)
    assert read
    before, after = sample.step_usd["auto-review"], whole.step_usd["auto-review"]
    assert before is not None and after is not None
    assert after - before == pytest.approx(read)
    assert sample.low_usd is not None and whole.low_usd is not None
    assert whole.low_usd - sample.low_usd == pytest.approx(read * planning.RANGE[0])
    assert whole.low_minutes > sample.low_minutes
    assert whole.step_usd["resolve-issues"] == sample.step_usd["resolve-issues"]


def test_a_run_with_an_editor_and_no_ai_review_is_not_charged_for_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    settings, _, (vid, *_) = _small_series(tmp_path, books=1)
    settings.review = settings.translate
    settings.refine_mode = "editor"
    before = planning.plan(settings, vid)
    settings.review_depth = "whole"
    after = planning.plan(settings, vid)
    assert (after.low_usd, after.low_minutes) == (before.low_usd, before.low_minutes)

    settings.auto_review = True
    reviewed = planning.plan(settings, vid)
    assert reviewed.low_usd is not None and after.low_usd is not None
    assert reviewed.low_usd > after.low_usd
    assert reviewed.low_minutes > after.low_minutes


def test_the_ai_review_takes_time_in_a_run_that_is_not_automatic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    settings, _, (vid, *_) = _small_series(tmp_path, books=1)
    settings.review = settings.translate
    alone = planning.plan(settings, vid)
    settings.auto_review = True
    assert planning.plan(settings, vid).low_minutes > alone.low_minutes


def test_the_plan_adds_the_reasoning_of_each_step_that_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    settings, series, (vid, *_) = _small_series(tmp_path, books=1)
    settings.review, settings.review_depth = settings.translate, "whole"
    quiet = planning.plan(settings, vid, mode="auto")
    assert not quiet.reasoning and not planning.queue_plan(settings, series).reasoning
    tokens = services.estimate(settings, vid).source_tokens

    def thought(step: ReasoningStep) -> float:
        cost = reasoning_cost(settings, settings.translate, step, "low", tokens)
        assert cost
        return cost

    def grown(level: StepEffort) -> tuple[float, planning.PipelinePlan]:
        plan = planning.plan(settings.model_copy(update={"effort": level}), vid, mode="auto")
        assert plan.low_usd is not None and quiet.low_usd is not None
        assert plan.reasoning and plan.low_minutes > quiet.low_minutes
        return (plan.low_usd - quiet.low_usd) / planning.RANGE[0], plan

    more, plan = grown(StepEffort(refine="low"))
    assert more == pytest.approx(thought("refine"))
    assert plan.step_usd["translate"] == quiet.step_usd["translate"]
    assert plan.sample_low_usd == quiet.sample_low_usd

    more, plan = grown(StepEffort(review="low"))
    assert more == pytest.approx(thought("review") + thought("read"))
    before, after = quiet.step_usd["resolve-issues"], plan.step_usd["resolve-issues"]
    assert before and after and after - before == pytest.approx(thought("review"))

    # Translating also sets the level of the pronoun fix and of the pass that translates again.
    more, plan = grown(StepEffort(translate="low"))
    redone = planning.AUTO_REDO_RATIO * planning.AUTO_REDO_ROUNDS
    assert more == pytest.approx(thought("translate") * (1 + redone) + thought("pronoun-fix"))
    assert plan.sample_low_usd and quiet.sample_low_usd
    assert plan.sample_low_usd > quiet.sample_low_usd

    low = settings.model_copy(update={"effort": StepEffort(translate="low")})
    assert planning.queue_plan(low, series).reasoning


def test_a_plan_on_a_local_model_is_free_and_says_where_it_runs(tmp_path: Path) -> None:
    # Ollama's plan showed "no price known" instead of nothing to pay.
    settings, vid = _volume(tmp_path)
    local = settings.all_on("ollama", "qwen3:8b")
    plan = planning.plan(local, vid)
    assert plan.local and plan.low_usd == 0 and plan.high_usd == 0 and plan.unpriced == []
    assert not planning.plan(settings, vid).local  # echo is a dry run, not a local model


def _small_series(tmp_path: Path, books: int = 10) -> tuple[Settings, int, list[int]]:
    """Books of a few lines each, on a priced model, already read ahead."""
    settings = Settings(data_dir=tmp_path / "d").all_on("deepseek", "deepseek-flash")
    settings.ensure_dirs()
    vols = []
    with open_db(settings.db_path) as conn:
        for n in range(1, books + 1):
            chapters = [Chapter("c.xhtml", "C", f"<p>Book {n} is short.</p>{SCENE_BREAK_BODY}")]
            epub = build_epub(tmp_path / f"b{n}.epub", chapters, title=f"Small {n}")
            vols.append(import_epub(conn, epub, books_dir=settings.books_dir, series="S"))
        series = int(conn.execute("SELECT id FROM series").fetchone()[0])
    return settings, series, vols


@pytest.mark.parametrize("mode", ["pipeline", "auto"])
def test_many_small_volumes_are_not_free_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: services.QueueMode
) -> None:
    # Each price was rounded to the cent before the sum: ten small books cost "0 to 0 USD".
    monkeypatch.setattr(planning, "_needs_prescan", lambda *_a: False)
    settings, series, vols = _small_series(tmp_path)
    real = services.estimate

    def read_ahead(s: Settings, v: int, **kw: object) -> Estimate:
        return real(s, v, **kw).model_copy(update={"phase1_usd": 0.0})  # type: ignore[arg-type]

    monkeypatch.setattr(services, "estimate", read_ahead)
    plans = [planning.plan(settings, v, mode="auto") for v in vols]
    assert all(p.high_usd and 0 < p.high_usd < 0.005 for p in plans)  # under half a cent each
    assert all((p.sample_low_usd or 0) > 0 and (p.step_usd["translate"] or 0) > 0 for p in plans)
    queue = planning.queue_plan(settings, series, mode=mode)
    assert queue.low_usd and queue.high_usd and queue.low_minutes > 0
    each = [real(settings, v).phase2_usd or 0.0 for v in vols]
    if mode == "auto":
        assert queue.high_usd == pytest.approx(sum(p.high_usd or 0.0 for p in plans))
        assert queue.high_minutes == pytest.approx(sum(p.high_minutes for p in plans))
    else:
        assert queue.high_usd == pytest.approx(sum(each) * planning.RANGE[1])


def test_one_volume_without_a_price_leaves_the_series_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only one volume is still to be read ahead, by a model of unknown price.
    settings, series, vols = _small_series(tmp_path, 3)
    settings = settings.model_copy(update={"prescan_map": ModelChoice.parse("openrouter:x/y")})
    monkeypatch.setattr(
        "yomiflow.infra.store.repo.prescan_done",
        lambda _conn, v, **_k: None if v == vols[1] else object(),
    )
    monkeypatch.setattr(services, "prescan_map_failures", lambda *_a: [])
    assert (planning.plan(settings, vols[0]).high_usd or 0) > 0
    assert planning.plan(settings, vols[1]).high_usd is None
    for mode in ("pipeline", "auto"):
        queue = planning.queue_plan(settings, series, mode=mode)
        assert queue.low_usd is None and queue.high_usd is None
        assert queue.unpriced == ["openrouter:x/y"]


def test_a_plan_tells_an_unknown_price_from_a_subscription_and_from_nothing(
    tmp_path: Path,
) -> None:
    # The app asks "stops past $5" when no model is unpriced: that has to be true.
    codex, unknown = "codex-cli:gpt-5.5", "openrouter:some/model"
    dry, vid = _volume(tmp_path)
    priced = dry.all_on("deepseek", "deepseek-flash")
    with open_db(dry.db_path) as conn:
        series = conn.execute("SELECT id FROM series").fetchone()[0]

    def said(settings: Settings, mode: services.QueueMode) -> tuple[list[str], list[str], bool]:
        plan = planning.plan(settings, vid, mode=mode)
        queue = planning.queue_plan(settings, series, mode=mode)
        assert not plan.local and plan.sample_quota == [m for m in plan.quota if m == codex_only]
        if mode == "auto":  # the step-by-step queue does not review
            assert (queue.unpriced, queue.quota) == (plan.unpriced, plan.quota)
            assert (queue.low_usd is None) == (plan.low_usd is None)
        return plan.unpriced, plan.quota, plan.low_usd is not None

    codex_only = None
    # Not even for the offline test model, which has no price either.
    for mode in ("pipeline", "auto"):
        assert said(dry, mode) == (["echo:echo"], [], False)
    assert said(priced, "pipeline") == ([], [], True)
    alone = planning.plan(priced, vid).high_usd or 0
    for review, unpriced, quota in ((unknown, [unknown], []), (codex, [], [codex])):
        mixed = priced.model_copy(update={"review": ModelChoice.parse(review)})
        assert said(mixed, "auto") == (unpriced, quota, not unpriced)
        # Step by step, the review model runs only when the settings ask for it.
        assert said(mixed, "pipeline") == ([], [], True)
        for on in ({"auto_review": True}, {"refine_mode": "editor"}):
            assert said(mixed.model_copy(update=on), "pipeline") == (unpriced, quota, not unpriced)
    # The money of the models beside a subscription is still quoted, and the cap covers it.
    helped = priced.model_copy(update={"review": ModelChoice.parse(codex), "auto_review": True})
    assert (planning.plan(helped, vid).high_usd or 0) >= alone > 0
    codex_only = codex
    whole = dry.all_on("codex-cli", "gpt-5.5")
    assert said(whole, "pipeline") == ([], [codex], True)
    only = planning.plan(whole, vid)
    assert only.high_usd == 0 == only.sample_high_usd
    assert not any(only.step_usd.values()) and only.step_usd["auto-review"] is None


def test_a_subscription_is_not_priced_by_a_model_of_the_same_name(tmp_path: Path) -> None:
    dry, vid = _volume(tmp_path)
    plan = planning.plan(dry.all_on("agy", "gemini-3.8-flash"), vid)
    assert (plan.low_usd, plan.high_usd, plan.quota) == (0, 0, ["agy:gemini-3.8-flash"])


@pytest.mark.parametrize(
    ("reader", "unpriced"), [("codex-cli:g", []), ("openrouter:x/y", ["openrouter:x/y"])]
)
def test_a_retry_of_failed_reading_names_its_models(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reader: str, unpriced: list[str]
) -> None:
    # Read ahead once, but some chapters failed: the run and the queue read those again.
    dry, vid = _volume(tmp_path)
    services.prescan(dry, vid)
    with open_db(dry.db_path) as conn:
        repo.add_event(conn, volume_id=vid, kind="prescan.done", payload={"map_failed": [1]})
        conn.commit()
    settings = dry.all_on("deepseek", "deepseek-flash").model_copy(
        update={"prescan_map": ModelChoice.parse(reader)}
    )
    with open_db(settings.db_path) as conn:
        series = conn.execute("SELECT id FROM series").fetchone()[0]
    quota = [] if unpriced else [reader]
    price = None if unpriced else 3.0
    monkeypatch.setattr("yomiflow.usecases.estimate.phase1_cost", lambda *_a, **_k: price)
    for plan in (planning.plan(settings, vid), planning.queue_plan(settings, series)):
        assert (plan.unpriced, plan.quota) == (unpriced, quota)
        # Its price is in the range: "0" would read as "only the subscription works here".
        assert plan.high_usd is None if unpriced else (plan.high_usd or 0) > 3


def test_api_plan_job_and_step_costs(tmp_path: Path) -> None:
    import time

    from fastapi.testclient import TestClient

    from yomiflow.interfaces.web.app import create_app

    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    plan = client.get(f"/api/v1/volumes/{vid}/plan").json()
    assert plan["needs_prescan"] and plan["volume_id"] == vid
    assert client.get("/api/v1/volumes/999/plan").status_code == 404
    assert client.get("/api/v1/volumes/999/step-costs").status_code == 404
    job = client.post(
        f"/api/v1/volumes/{vid}/jobs", json={"kind": "pipeline", "review_characters": True}
    ).json()["job_id"]
    for _ in range(300):
        row = client.get(f"/api/v1/jobs/{job}").json()
        if row["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert row["status"] == "done" and "chờ xem nhân vật" in row["message"]
    assert row["outcome"] == "pipeline_review" and row["outcome_data"] == {}
    steps = [c["step"] for c in client.get(f"/api/v1/volumes/{vid}/step-costs").json()]
    assert steps == ["prescan"]


def test_flagged_pairs_stop_the_run_even_unasked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(services, "flagged_pairs", lambda _s, _v: 1)
    first = pipeline.run(settings, vid)
    assert first.stopped_for_review and first.steps_done == ["prescan"]
    services.approve_bible(settings, vid)  # the user looked: the run goes on
    assert pipeline.run(settings, vid).steps_done == list(planning.STEPS)


def test_review_characters_stops_after_reading_ahead_then_resumes(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    first = pipeline.run(settings, vid, review_characters=True)
    assert first.stopped_for_review and first.steps_done == ["prescan"]
    with open_db(settings.db_path) as conn:
        assert repo.volume_progress(conn, vid)[1] == 0  # nothing translated, nothing paid
    from yomiflow.usecases import services

    services.approve_bible(settings, vid)
    second = pipeline.run(settings, vid, review_characters=True)
    assert second.steps_done == list(planning.STEPS)


CONTENTS = "<h1>Contents</h1>" + "".join(f"<p>Chapter {n}</p>" for n in range(1, 7))


def _book(tmp_path: Path) -> tuple[Settings, int]:
    """A contents page, then two real chapters: the sample must skip the contents."""
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    chapters = [
        Chapter("toc.xhtml", "Contents", CONTENTS),
        Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY + SCENE_BREAK_BODY),
        Chapter("c2.xhtml", "Chapter Two", SCENE_BREAK_BODY),
    ]
    epub = build_epub(tmp_path / "b.epub", chapters)
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    return settings, vid


def test_a_sample_reads_ahead_then_translates_only_the_first_real_chapter(
    tmp_path: Path,
) -> None:
    settings, vid = _book(tmp_path)
    with open_db(settings.db_path) as conn:
        toc, one, two = (c.id for c in repo.list_chapters(conn, vid))
    pick = services.sample_chapter(settings, vid)
    assert (pick.chapter_id, pick.title) == (one, "Chapter One") and 0.5 < pick.share < 1
    seen: list[float] = []
    result = pipeline.run(settings, vid, chapter_ids=[one], progress=lambda f, _m: seen.append(f))
    assert result.steps_done == ["prescan", "translate", "qa"] and not result.stopped_for_review
    assert seen[-1] == pytest.approx(1.0)  # three steps still fill the bar
    with open_db(settings.db_path) as conn:
        done = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, volume_id=vid)])
        by_chapter = {
            c: {s.id in done for s in repo.list_segments(conn, chapter_id=c)}
            for c in (toc, one, two)
        }
        # The trial's cost question covered only the trial: the notebook is not approved.
        assert not repo.bible_approved(conn, vid)
    assert by_chapter == {toc: {False}, one: {True}, two: {False}}
    trial = _scene_calls(settings)
    # The full run afterwards translates only the rest: trial + rest = one full run.
    pipeline.run(settings, vid)
    with open_db(settings.db_path) as conn:
        assert _every_line_written(conn, vid)
    fresh, fresh_vid = _book(tmp_path / "fresh")
    pipeline.run(fresh, fresh_vid)
    assert _scene_calls(settings) == _scene_calls(fresh) and trial < _scene_calls(fresh)


def _evening(lines: int) -> str:
    return "".join(f"<p>“It is late,” said Rin, line {i} of many.</p>" for i in range(lines))


def _opening(tmp_path: Path, first: Chapter) -> str:
    """Title of the chapter a trial picks in a book of long chapters that opens with ``first``."""
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    chapters = [first, Chapter("c1.xhtml", "Chapter One", _evening(400))]
    chapters.append(Chapter("c2.xhtml", "Chapter Two", _evening(400)))
    epub = build_epub(tmp_path / "b.epub", chapters)
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    return services.sample_chapter(settings, vid).title


_LONG_TITLES = "".join(
    f"<p>Loss {n}: The Childhood Friend Strikes Out Again</p>" for n in range(1, 18)
)
_CREDITS = "".join(f"<p>{t}</p>" for t in ["All rights reserved, line after line of it."] * 40)


@pytest.mark.parametrize(
    ("title", "body"),
    [
        # A trial of a real book translated its contents page: 17 long chapter titles.
        ("Table of Contents", _LONG_TITLES),
        ("Copyright", f"{_CREDITS}<p>ISBN: 978-1-64827-000-0</p>"),
        ("Foreword", "<p>“Let’s do this,” I said, and I opened the book at last.</p>" * 10),
    ],
)
def test_a_trial_skips_pages_that_are_not_the_story(tmp_path: Path, title: str, body: str) -> None:
    assert _opening(tmp_path, Chapter("a.xhtml", title, body)) == "Chapter One"


def test_a_trial_takes_a_prologue_of_a_fair_length(tmp_path: Path) -> None:
    assert _opening(tmp_path, Chapter("a.xhtml", "Prologue", _evening(40))) == "Prologue"


def test_a_trial_reports_only_its_own_chapter(tmp_path: Path) -> None:
    # The inbox said "2687 errors": every line of the chapters nobody had asked for yet.
    settings, vid = _book(tmp_path)
    one = services.sample_chapter(settings, vid).chapter_id
    pipeline.run(settings, vid, chapter_ids=[one])
    with open_db(settings.db_path) as conn:
        issues = repo.list_qa_issues(conn, volume_id=vid)
        mine = {s.id for s in repo.list_segments(conn, chapter_id=one)}
    assert issues and {i.segment_id for i in issues} <= mine


def test_a_trial_needs_no_review_model(tmp_path: Path) -> None:
    from yomiflow.interfaces.web.jobs.kinds import start_checked
    from yomiflow.interfaces.web.jobs.manager import JobManager
    from yomiflow.usecases.config import ModelChoice
    from yomiflow.usecases.services import ModelNotReadyError

    settings, vid = _book(tmp_path)
    settings = settings.model_copy(
        update={
            "refine_mode": "editor",
            "auto_review": True,
            "review": ModelChoice(provider="deepseek", model="deepseek-v4-pro"),  # no key here
        }
    )
    plan = planning.plan(settings, vid)
    assert not plan.ready and plan.sample_ready
    manager = JobManager(settings.db_path)
    try:
        with pytest.raises(ModelNotReadyError):
            start_checked(manager, settings, vid, "pipeline")
        job, created = start_checked(manager, settings, vid, "sample")
        assert job and created
    finally:
        manager.close()


def test_translating_does_not_need_a_working_review_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.usecases.config import ModelChoice

    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    settings, vid = _book(tmp_path)
    settings = settings.model_copy(
        update={
            "translate": ModelChoice(provider="deepseek", model="deepseek-v4-pro"),
            "translate_chain": [],
            "fallback": None,
            "review": ModelChoice(provider="removed-from-config", model="m"),
        }
    )
    assert not services.translator(settings, vid).rescuers


def test_ai_review_and_learning_have_their_own_cost_lines(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    spent = {
        "translate.scene": 1.0,
        "review.resolve": 0.2,
        "review.audit": 0.3,
        "reference.learn": 0.4,
    }
    with open_db(settings.db_path) as conn:
        for purpose, usd in spent.items():
            conn.execute(
                "INSERT INTO llm_call (volume_id, purpose, provider, model, cost_usd) "
                "VALUES (?, ?, 'p', 'm', ?)",
                (vid, purpose, usd),
            )
    costs = {c.step: c.cost_usd for c in planning.step_costs(settings, vid)}
    assert costs == {"translate": 1.0, "review": 0.5, "learn": 0.4}


def test_lines_polished_later_are_not_counted_as_translated_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.state import RunStats

    settings, vid = _volume(tmp_path)
    services.prescan(settings, vid)
    monkeypatch.setattr(services, "translate", lambda *_a, **_k: RunStats(segments_written=42))
    monkeypatch.setattr(services, "refine", lambda *_a, **_k: RunStats(segments_written=13))
    assert pipeline.run(settings, vid).written == 42  # was 55 for a book of 42 lines


def _scene_calls(settings: Settings) -> int:
    with open_db(settings.db_path) as conn:
        query = "SELECT COUNT(*) FROM llm_call WHERE purpose = 'translate.scene'"
        return int(conn.execute(query).fetchone()[0])


def test_a_trial_leaves_the_character_review_to_the_reader(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    one = services.sample_chapter(settings, vid).chapter_id
    pipeline.run(settings, vid, chapter_ids=[one])
    later = pipeline.run(settings, vid, review_characters=True)
    assert later.stopped_for_review and later.steps_done == ["prescan"]
    with pytest.raises(ValueError):
        pipeline.run(settings, vid, chapter_ids=[])  # never "every chapter" by accident


def test_a_trial_with_failed_lines_reports_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.interfaces.web.jobs.kinds import job_fn

    settings, vid = _book(tmp_path)
    monkeypatch.setattr(
        services, "translate", lambda *_a, **_k: RunStats(segments_written=3, segments_failed=2)
    )
    out = job_fn(settings, vid, "sample")(lambda _f, _m: None, threading.Event())
    assert out.code == "sample"
    assert out.data == {"chapter": "Chapter One", "written": 3, "failed": 2}


def test_the_plan_prices_the_trial_below_the_whole_run(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d")  # default models are priced; nothing is called
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "b.epub",
        [
            Chapter("toc.xhtml", "Contents", CONTENTS),
            Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY + SCENE_BREAK_BODY),
            Chapter("c2.xhtml", "Chapter Two", SCENE_BREAK_BODY),
        ],
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    p = planning.plan(settings, vid)
    assert p.sample_low_usd is not None and p.low_usd is not None
    assert p.sample_high_usd is not None and p.high_usd is not None
    # Reading ahead is most of a tiny book's bill, so the two can round to the same cents.
    assert 0 < p.sample_low_usd <= p.sample_high_usd <= p.high_usd
    # Each paid button quotes its own step; together they make the run.
    steps = p.step_usd
    assert set(steps) == {
        "prescan",
        "translate",
        "pronoun-fix",
        "refine",
        "auto-review",
        "resolve-issues",
    }
    priced = [v for v in steps.values() if v is not None]
    assert len(priced) == 6 and all(v > 0 for v in priced)
    assert p.low_usd <= round(sum(priced), 2) <= p.high_usd


def test_a_sample_job_reports_its_chapter(tmp_path: Path) -> None:
    import time

    from fastapi.testclient import TestClient

    from yomiflow.interfaces.web.app import create_app

    settings, vid = _book(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    job = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "sample"}).json()["job_id"]
    for _ in range(300):
        row = client.get(f"/api/v1/jobs/{job}").json()
        if row["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert row["status"] == "done" and row["outcome"] == "sample"
    assert row["outcome_data"]["chapter"] == "Chapter One" and row["outcome_data"]["failed"] == 0
    assert row["outcome_data"]["written"] > 0


def test_auto_run_approves_the_notebook_and_never_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(services, "flagged_pairs", lambda _s, _v: 2)
    result = pipeline.run_auto(settings, vid)
    assert result.steps_done == list(pipeline.AUTO_STEPS) and result.failed == 0
    with open_db(settings.db_path) as conn:
        assert repo.bible_approved(conn, vid)
    # One button ends with the book: the file is in the library's folder.
    assert result.file.endswith(".epub") and (settings.out_dir / result.file).is_file()


@pytest.mark.parametrize(
    ("error", "says"),
    [
        (PermissionError(13, "Permission denied", "S 1.epub"), "auto_export_locked"),
        (PermissionError(13, "Denied", "a.tmp", None, "S 1.epub"), "auto_export_locked"),
        (OSError(28, "No space left on device", "S 1.epub"), "auto_export_failed"),
    ],
)
def test_auto_run_names_the_file_it_could_not_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: OSError, says: str
) -> None:
    from yomiflow.shared.errors import code_of

    def broken(*_a: object, **_k: object) -> None:
        raise error

    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(services, "export", broken)
    with pytest.raises(pipeline.PipelineError, match=r"S 1\.epub") as err:
        pipeline.run_auto(settings, vid)
    code = code_of(err.value)
    assert code is not None and code[0] == says and code[1]["path"] == "S 1.epub"


def test_auto_run_reviews_even_when_the_setting_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.audit import AuditReport

    settings, vid = _volume(tmp_path)
    settings = settings.model_copy(update={"auto_review": False})
    seen: dict[str, object] = {}

    def fake_review(*_a: object, **kw: object) -> AuditReport:
        seen.update(kw)
        return AuditReport(
            volume_id=vid,
            model="mock-model",
            ran_at="2026-12-23T00:00:00+00:00",
            overall_score=91,
            terminology_score=90,
            consistency_score=90,
            style_score=92,
            verdict="ready",
            auto_cycle=True,
            auto_fixed=2,
            auto_dismissed=1,
            escalated=1,
            rejected=0,
            redo_rounds=1,
            redo_written=3,
            open_issues=1,
            open_errors=0,
        )

    monkeypatch.setattr(services, "auto_cycle_current", lambda *_a, **_k: False)
    monkeypatch.setattr(services, "auto_review", fake_review)
    result = pipeline.run_auto(settings, vid)
    assert seen["run_editor"] is False
    assert seen["max_rounds"] == pipeline.AUTO_REVIEW_MAX_ROUNDS
    assert seen["redo_rounds"] == planning.AUTO_REDO_ROUNDS
    assert seen["auto_cycle"] is True
    assert (
        result.fixed,
        result.dismissed,
        result.escalated,
        result.redo_written,
        result.open_issues,
        result.score,
        result.verdict,
    ) == (2, 1, 1, 3, 1, 91, "ready")


def test_auto_run_skips_a_current_audit_and_keeps_its_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = 0
    original = services.auto_review

    def spy(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)  # type: ignore[arg-type]

    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(services, "auto_review", spy)
    first = pipeline.run_auto(settings, vid)
    assert calls == 1
    second = pipeline.run_auto(settings, vid)
    assert calls == 1
    assert second.steps_done == ["qa", "export"]  # no model has anything left to do
    assert (second.open_issues, second.score) == (first.open_issues, first.score)
    assert (second.redo_written, second.redo_rounds) == (
        first.redo_written,
        first.redo_rounds,
    )


def test_a_few_failed_lines_do_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One line no model gets right used to cost the reader the editing, the checks and the file."""
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.interfaces.web.jobs.kinds import job_fn

    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(
        services, "translate", lambda *_a, **_k: RunStats(segments_written=3, segments_failed=2)
    )
    result = pipeline.run_auto(settings, vid)
    assert result.steps_done == list(pipeline.AUTO_STEPS)
    assert (result.failed, result.stopped_on_errors) == (2, False) and result.file
    out = job_fn(settings, vid, "auto")(lambda _f, _m: None, threading.Event())
    assert out.code == "auto_exported_missing"
    assert (out.data["failed"], out.data["file"]) == (2, result.file)

    plain = pipeline.run(settings, vid)
    assert plain.steps_done == list(planning.STEPS) and plain.failed == 2
    out = job_fn(settings, vid, "pipeline")(lambda _f, _m: None, threading.Event())
    assert (out.code, out.data) == ("pipeline_done_missing", {"written": 3, "failed": 2})


@pytest.mark.parametrize(
    ("lines", "failed", "stop"),
    [(100, 5, False), (100, 6, True), (1000, 20, False), (1000, 21, True)],
)
def test_how_many_failed_lines_stop_a_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lines: int, failed: int, stop: bool
) -> None:
    settings, vid = _volume(tmp_path)
    monkeypatch.setattr(repo, "volume_progress", lambda *_a: (lines, 0, 0))
    assert services.too_many_failed(settings, vid, failed) is stop


def test_a_book_done_but_for_a_few_lines_says_so_and_why(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    pipeline.run(settings, vid)
    assert services.volume_summary(settings, vid).left_out == 0
    with open_db(settings.db_path) as conn:
        gone = repo.list_segments(conn, volume_id=vid)[1]
        conn.execute("DELETE FROM translation WHERE segment_id = ?", (gone.id,))
        assert repo.last_failures(conn, vid) == {}
        conn.commit()
    assert services.volume_summary(settings, vid).left_out == 0  # not tried yet: the run goes on
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.record_attempt(
            conn,
            segment_id=gone.id,
            text="",
            origin="llm",
            model="m",
            cache_key=None,
            valid=False,
            error="[2] thiếu đoạn này",
        )
    assert services.volume_summary(settings, vid).left_out == 1
    [why] = [i for i in services.qa(settings, vid) if i.code == "untranslated"]
    assert why.message.endswith("Lần thử cuối: thiếu đoạn này")


def test_auto_run_stops_after_failed_lines_before_editing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.interfaces.web.jobs.kinds import job_fn

    settings, vid = _volume(tmp_path)
    touched: list[str] = []
    monkeypatch.setattr(
        services, "translate", lambda *_a, **_k: RunStats(segments_written=3, segments_failed=6)
    )
    monkeypatch.setattr(services, "refine", lambda *_a, **_k: touched.append("refine"))
    result = pipeline.run_auto(settings, vid)
    assert result.steps_done == ["prescan", "translate"]
    assert (result.failed, result.stopped_on_errors) == (6, True) and touched == []
    out = job_fn(settings, vid, "auto")(lambda _f, _m: None, threading.Event())
    assert out.code == "pipeline_failed" and out.data == {"failed": 6}


def test_auto_plan_prices_review_and_redo_and_needs_the_review_model(
    tmp_path: Path,
) -> None:
    from yomiflow.interfaces.web.jobs.kinds import start_checked
    from yomiflow.interfaces.web.jobs.manager import JobManager
    from yomiflow.usecases.config import ModelChoice
    from yomiflow.usecases.services import ModelNotReadyError

    settings, vid = _volume(tmp_path)
    settings = settings.model_copy(
        update={"review": ModelChoice(provider="deepseek", model="deepseek-v4-pro")}
    )
    base = planning.plan(settings, vid)
    auto = planning.plan(settings, vid, mode="auto")
    assert base.mode == "pipeline" and auto.mode == "auto"
    assert not auto.ready and len(auto.not_ready) == len(base.not_ready) + 1
    manager = JobManager(settings.db_path)
    try:
        with pytest.raises(ModelNotReadyError):
            start_checked(manager, settings, vid, "auto")
    finally:
        manager.close()

    priced = Settings(data_dir=tmp_path / "p")  # default models have known prices
    priced.ensure_dirs()
    epub = build_epub(
        tmp_path / "p.epub",
        [Chapter(f"c{n}.xhtml", f"C{n}", SCENE_BREAK_BODY * 40) for n in range(1, 6)],
    )
    with open_db(priced.db_path) as conn:
        pvid = import_epub(conn, epub, books_dir=priced.books_dir, series="S")
    pipe_p = planning.plan(priced, pvid)
    auto_p = planning.plan(priced, pvid, mode="auto")
    assert pipe_p.low_usd is not None and auto_p.low_usd is not None
    assert pipe_p.high_usd is not None and auto_p.high_usd is not None
    assert auto_p.low_usd > pipe_p.low_usd and auto_p.high_usd > pipe_p.high_usd
    assert auto_p.low_minutes > pipe_p.low_minutes


def test_api_auto_plan_and_job(tmp_path: Path) -> None:
    import time

    from fastapi.testclient import TestClient

    from yomiflow.interfaces.web.app import create_app

    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    plan = client.get(f"/api/v1/volumes/{vid}/plan", params={"mode": "auto"}).json()
    assert plan["mode"] == "auto" and plan["volume_id"] == vid
    assert client.get(f"/api/v1/volumes/{vid}/plan", params={"mode": "bogus"}).status_code == 422
    job = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "auto"}).json()["job_id"]
    for _ in range(600):
        row = client.get(f"/api/v1/jobs/{job}").json()
        if row["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    assert row["status"] == "done" and row["outcome"] in ("auto_exported", "auto_exported_open")
    assert "written" in row["outcome_data"] and "open" in row["outcome_data"]
