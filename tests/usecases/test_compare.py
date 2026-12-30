"""Blind model comparison on the sample chapter (ADR-0020)."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import translator_responder

from yomiflow.infra.llm.errors import AccountError, BudgetExceededError, LocalServerDownError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest, Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.kinds import CompareSpec, UnknownJobError, job_fn
from yomiflow.shared.errors import Cancelled, code_of
from yomiflow.usecases import comparing, planning, services
from yomiflow.usecases.config import ModelChoice, Settings, StepEffort
from yomiflow.usecases.library.importing import import_epub

# Two priced model ids on the offline echo profile: the mock answers for both, and the price
# table gives each call a cost so the budget and the per-side costs are real numbers.
FAST = "echo:deepseek-flash"
PRO = "echo:deepseek-v4-pro"
# What each model puts in front of its lines; neither names the model.
MARK = {"deepseek-flash": "P·", "deepseek-v4-pro": "Q·"}

CONTENTS = "<h1>Contents</h1>" + "".join(f"<p>Chapter {n}</p>" for n in range(1, 7))


def _responder(request: LLMRequest) -> str:
    reply = translator_responder(request)
    mark = MARK.get(request.model)
    return reply if mark is None else reply.replace("VI·", mark)


@pytest.fixture
def mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every runner the services build talks to the mock (no network, no key)."""
    monkeypatch.setattr(
        services.runners, "make_provider", lambda *_a, **_k: MockProvider(responder=_responder)
    )


def _book(tmp_path: Path) -> tuple[Settings, int]:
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


def _dump(conn: sqlite3.Connection, table: str) -> list[tuple[Any, ...]]:
    query = {"translation": "SELECT * FROM translation", "scene_turn": "SELECT * FROM scene_turn"}
    return [tuple(r) for r in conn.execute(query[table]).fetchall()]


def _events(settings: Settings, kind: str) -> int:
    with open_db(settings.db_path) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM event WHERE kind = ?", (kind,)).fetchone()[0])


@pytest.mark.usefixtures("mocked")
def test_both_models_translate_the_sample_and_the_volume_keeps_its_own(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    services.translate(settings, vid)  # the volume's own translation (mock "echo" model)
    sample = services.sample_chapter(settings, vid)
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, chapter_id=sample.chapter_id)[1]
    services.edit_segment(settings, line.id, "Câu tôi tự sửa.")
    with open_db(settings.db_path) as conn:
        before = (_dump(conn, "translation"), _dump(conn, "scene_turn"))

    run = comparing.compare(settings, vid, [FAST, PRO])

    with open_db(settings.db_path) as conn:
        assert (_dump(conn, "translation"), _dump(conn, "scene_turn")) == before
        purposes = {t.purpose for t in repo.totals_by_purpose(conn, vid)}
    assert run.chapter == "Chapter One" and run.verdict is None
    assert run.models == sorted([FAST, PRO]) and run.cost_usd > 0
    assert all(x.texts[0] and x.texts[1] for x in run.lines)  # every line, the hand-edited one too
    sides = [{(x.texts[n] or "")[:2] for x in run.lines} for n in (0, 1)]
    assert sides in ([{"P·"}, {"Q·"}], [{"Q·"}, {"P·"}])  # each side is one model alone
    # A comparison is counted apart from the translation (and named so on the cost breakdown).
    assert any(p.startswith("compare.") for p in purposes)
    assert "compare" in {c.step for c in planning.step_costs(settings, vid)}
    # Its scratch copy of the database is gone.
    assert not list(settings.data_dir.glob("compare-*"))


@pytest.mark.usefixtures("mocked")
def test_models_stay_hidden_until_the_pick_then_both_are_revealed(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO])
    blind = services.compare_state(settings, vid)
    assert blind.run is not None and blind.run.verdict is None and blind.series_last is None
    # Apart from the sorted pair, nothing in the page's data says which model is A.
    page = blind.run.model_dump(exclude={"models"})
    assert "deepseek" not in repr(page)

    verdict = services.pick_compare(settings, vid, run.run_id, "A")
    a_mark = next(x.texts[0] for x in run.lines if x.texts[0])[:2]
    assert MARK[verdict.sides[0].model.split(":", 1)[1]] == a_mark
    assert {x.model for x in verdict.sides} == {FAST, PRO}
    assert verdict.winner == verdict.sides[0].model
    assert verdict.sides[0].cost_usd > 0 and verdict.sides[1].cost_usd > 0
    assert verdict.sides[0].cost_usd + verdict.sides[1].cost_usd == pytest.approx(run.cost_usd)
    assert _events(settings, services.COMPARE_PICK_EVENT) == 1

    seen = services.compare_state(settings, vid)
    assert seen.run is not None and seen.run.verdict == verdict
    assert seen.series_last == verdict
    # The first pick stands: a second click does not record or change anything.
    again = services.pick_compare(settings, vid, run.run_id, "B")
    assert again == verdict and _events(settings, services.COMPARE_PICK_EVENT) == 1


@pytest.mark.usefixtures("mocked")
def test_about_the_same_has_no_winner_and_shows_on_the_next_volume(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO])
    verdict = services.pick_compare(settings, vid, run.run_id, "same")
    assert verdict.choice == "same" and verdict.winner is None
    epub = build_epub(tmp_path / "v2.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        other = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    state = services.compare_state(settings, other)
    assert state.run is None and state.series_last == verdict  # per series, not per volume


@pytest.mark.usefixtures("mocked")
def test_a_pick_for_a_run_of_another_volume_is_not_found(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO])
    epub = build_epub(tmp_path / "v2.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        other = import_epub(conn, epub, books_dir=settings.books_dir, series="T")
    with pytest.raises(NotFoundError):
        services.pick_compare(settings, other, run.run_id, "A")
    with pytest.raises(NotFoundError):
        services.pick_compare(settings, vid, run.run_id + 999, "A")


@pytest.mark.parametrize(
    ("a", "b", "code"),
    [
        (FAST, FAST, "compare_same_model"),
        (FAST, " echo:deepseek-flash ", "compare_same_model"),
        (FAST, "echo:some-model:free", "free_model_refused"),
        (FAST, ":nothing", "compare_bad_model"),
        (FAST, "echo", "compare_bad_model"),
        (FAST, "echo:", "compare_bad_model"),
        (FAST, "echo: ", "compare_bad_model"),
    ],
)
def test_bad_pairs_are_refused_before_anything_is_paid(a: str, b: str, code: str) -> None:
    with pytest.raises(ValueError) as err:
        services.compare_routes(Settings(), [a, b])
    found = code_of(err.value)
    assert found is not None and found[0] == code


def test_a_compare_job_needs_its_two_models() -> None:
    with pytest.raises(UnknownJobError):
        job_fn(Settings(), 1, "compare")


@pytest.mark.usefixtures("mocked")
def test_the_budget_stops_a_comparison_and_nothing_is_stored(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    services.prescan(settings, vid)  # so the cap meets the comparison itself
    with open_db(settings.db_path) as conn:
        before = _dump(conn, "translation")
    with pytest.raises(BudgetExceededError):
        comparing.compare(settings, vid, [FAST, PRO], budget_usd=1e-9)
    capped = settings.model_copy(update={"budget_usd": 1e-9})  # the volume's own cap holds too
    with pytest.raises(BudgetExceededError):
        comparing.compare(capped, vid, [FAST, PRO])
    with open_db(settings.db_path) as conn:
        assert _dump(conn, "translation") == before
    assert _events(settings, services.COMPARE_RUN_EVENT) == 0


@pytest.mark.usefixtures("mocked")
def test_a_stopped_comparison_leaves_no_run(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    cancel = threading.Event()

    def progress(_f: float, msg: str) -> None:
        if msg.startswith("2/3"):
            cancel.set()  # stop pressed while side A translates

    with pytest.raises(Cancelled):
        comparing.compare(settings, vid, [FAST, PRO], progress=progress, cancel=cancel)
    assert _events(settings, services.COMPARE_RUN_EVENT) == 0
    assert not list(settings.data_dir.glob("compare-*"))


@pytest.mark.usefixtures("mocked")
def test_progress_counts_three_steps_without_naming_a_model(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    seen: list[tuple[float, str]] = []
    comparing.compare(settings, vid, [FAST, PRO], progress=lambda f, m: seen.append((f, m)))
    steps = [m.split(":")[0] for _f, m in seen if m.endswith("bắt đầu") or m.startswith("1/3")]
    assert steps[0] == "1/3 Đọc trước"
    # "Lượt 1/2", never "A/B": the sides run in an order of their own, so neither the
    # progress nor the cost climbing during one of them tells which side is which model.
    assert {m.split(":")[0] for _f, m in seen} == {"1/3 Đọc trước", "2/3 Lượt 1", "3/3 Lượt 2"}
    assert all("deepseek" not in m and "Bản" not in m for _f, m in seen)
    fracs = [f for f, _m in seen]
    assert fracs == sorted(fracs) and fracs[-1] == pytest.approx(1.0)


def test_a_comparison_never_resets_the_real_database(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    with open_db(settings.db_path) as conn:
        chapter = repo.list_chapters(conn, vid)[1].id
        with pytest.raises(StoreError):
            repo.reset_chapter_in_copy(conn, chapter)


def test_the_plan_prices_two_trials_from_the_estimate(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "d")  # priced default models; nothing is called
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
    own = str(settings.translate)
    plan = comparing.compare_plan(settings, vid, [own, "deepseek:deepseek-v4-pro"])
    volume = planning.plan(settings, vid)
    assert plan.chapter == "Chapter One" and plan.needs_prescan
    # The same guess from two formulas (one counts whole tokens): equal to a reader.
    assert (plan.sample_low_usd, plan.sample_high_usd) == pytest.approx(
        (volume.sample_low_usd, volume.sample_high_usd), rel=1e-3
    )
    assert plan.low_usd is not None and plan.high_usd is not None
    assert plan.sample_low_usd is not None and plan.low_usd >= plan.sample_low_usd
    # The same model twice would cost reading ahead + two chapters: "about twice a trial".
    same = comparing.compare_plan(settings, vid, [own, f"{own}x"])
    assert same.unpriced == [f"{own}x"] and same.low_usd is None
    with pytest.raises(ValueError):
        comparing.compare_plan(settings, vid, [own, own])
    # A subscription beside a paid model: its name, and the price of the other one.
    codex = "codex-cli:gpt-5.5"
    mixed = comparing.compare_plan(settings, vid, [own, codex])
    assert mixed.quota == [codex] and mixed.unpriced == [] and (mixed.high_usd or 0) > 0
    on_codex = settings.model_copy(update={"translate": ModelChoice.parse(codex)})
    assert comparing.compare_plan(on_codex, vid, [own, codex]).sample_low_usd is None
    # A trial that reads ahead on a subscription is not free, though it costs no money.
    reads = {"prescan_map": ModelChoice.parse(codex), "translate": ModelChoice.parse("ollama:a")}
    reads["prescan_reduce"] = reads["prescan_map"]
    on_plan = comparing.compare_plan(settings.model_copy(update=reads), vid, [own, f"{own}x"])
    assert on_plan.needs_prescan and on_plan.sample_high_usd is None


def _wait(client: TestClient, job: int) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for _ in range(500):
        row = client.get(f"/api/v1/jobs/{job}").json()
        if row["status"] not in ("queued", "running"):
            break
        time.sleep(0.02)
    return row


@pytest.mark.usefixtures("mocked")
def test_api_compare_then_pick_then_reveal(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    assert client.get(f"/api/v1/volumes/{vid}/compare").json() == {
        "run": None,
        "series_last": None,
    }
    plan = client.get(f"/api/v1/volumes/{vid}/compare/plan", params={"routes": [FAST, PRO]})
    assert plan.status_code == 200 and plan.json()["ready"] is True
    started = client.post(f"/api/v1/volumes/{vid}/compare", json={"routes": [FAST, PRO]})
    assert started.status_code == 200
    row = _wait(client, started.json()["job_id"])
    assert row["kind"] == "compare" and row["status"] == "done" and row["outcome"] == "compare"
    assert "deepseek" not in row["message"] and row["outcome_data"]["chapter"] == "Chapter One"

    state = client.get(f"/api/v1/volumes/{vid}/compare").json()
    run = state["run"]
    assert (
        run["verdict"] is None
        and run["lines"]
        and set(run["lines"][0])
        == {
            "segment_id",
            "source",
            "texts",
        }
    )
    picked = client.post(
        f"/api/v1/volumes/{vid}/compare/pick", json={"run_id": run["run_id"], "choice": "B"}
    )
    assert picked.status_code == 200
    body = picked.json()
    assert body["choice"] == "B" and body["winner"] == body["sides"][1]["model"]
    assert {x["model"] for x in body["sides"]} == {FAST, PRO}
    after = client.get(f"/api/v1/volumes/{vid}/compare").json()
    assert after["run"]["verdict"] == body and after["series_last"] == body


@pytest.mark.usefixtures("mocked")
def test_api_refusals(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    same = client.post(f"/api/v1/volumes/{vid}/compare", json={"routes": [FAST, FAST]})
    assert same.status_code == 422 and same.json()["code"] == "compare_same_model"
    plan = client.get(f"/api/v1/volumes/{vid}/compare/plan", params={"routes": [FAST, FAST]})
    assert plan.status_code == 422
    # A provider with no connection is refused before the cost is spent (409, as for a job).
    missing = client.post(f"/api/v1/volumes/{vid}/compare", json={"routes": [FAST, "nope:model"]})
    assert missing.status_code == 409
    # The generic job route cannot start a comparison without its two models.
    assert client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "compare"}).status_code == 422
    for path in ("/api/v1/volumes/999/compare", "/api/v1/volumes/999/compare/plan"):
        params = {"routes": [FAST, PRO]}
        assert client.get(path, params=params).status_code == 404
    gone = client.post("/api/v1/volumes/999/compare", json={"routes": [FAST, PRO]})
    assert gone.status_code == 404
    pick = client.post(f"/api/v1/volumes/{vid}/compare/pick", json={"run_id": 12345, "choice": "A"})
    assert pick.status_code == 404
    bad = client.post(f"/api/v1/volumes/{vid}/compare/pick", json={"run_id": 1, "choice": "G"})
    assert bad.status_code == 422
    # An id SQLite cannot hold is a bad request, not a server error.
    huge = client.post(f"/api/v1/volumes/{vid}/compare/pick", json={"run_id": 2**70, "choice": "A"})
    assert huge.status_code == 422
    long = client.get(
        f"/api/v1/volumes/{vid}/compare/plan", params={"routes": ["x:" + "y" * 400, PRO]}
    )
    assert long.status_code == 422


@pytest.mark.usefixtures("mocked")
def test_the_job_outcome_names_the_chapter_and_run_but_no_model(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    fn = job_fn(settings, vid, "compare", compare=CompareSpec((FAST, PRO)))
    out = fn(lambda _f, _m: None, threading.Event())
    state = services.compare_state(settings, vid)
    assert state.run is not None
    assert out.code == "compare"
    assert out.data == {"chapter": "Chapter One", "run": state.run.run_id, "models": 2}
    assert "deepseek" not in out.message


@pytest.mark.usefixtures("mocked")
@pytest.mark.parametrize(("coin", "a_model"), [(0, FAST), (1, PRO)])
def test_the_server_draws_which_model_is_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coin: int, a_model: str
) -> None:
    monkeypatch.setattr("yomiflow.usecases.services.compare.secrets.randbelow", lambda _n: coin)
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO])
    assert run.models == sorted([FAST, PRO])  # the page's data is the same either way
    verdict = services.pick_compare(settings, vid, run.run_id, "A")
    assert verdict.sides[0].model == a_model
    assert next(x.texts[0] for x in run.lines if x.texts[0])[:2] == MARK[a_model.split(":", 1)[1]]


@pytest.mark.usefixtures("mocked")
def test_a_copy_left_by_a_killed_comparison_is_swept_on_the_next_one(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    # The app was closed mid-comparison twice: once long ago, once just now (still running, as
    # far as this run can tell). A folder that is not ours keeps its files whatever its age.
    old = settings.data_dir / "compare-killed"
    recent = settings.data_dir / "compare-running"
    mine = settings.data_dir / "compare-notes"
    for folder, name in ((old, "copy.scratch.db"), (recent, "copy.scratch.db"), (mine, "a.txt")):
        folder.mkdir()
        (folder / name).write_bytes(b"x")
    week_ago = time.time() - 7 * 86_400
    for path in (old / "copy.scratch.db", old, mine / "a.txt", mine):
        os.utime(path, (week_ago, week_ago))

    comparing.compare(settings, vid, [FAST, PRO])

    assert not old.exists()
    assert (recent / "copy.scratch.db").exists() and (mine / "a.txt").exists()


def test_same_model_id_on_two_providers_does_not_hit_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm.profiles import ProviderProfile

    settings, vid = _book(tmp_path)
    providers = {
        **settings.providers,
        "alt": ProviderProfile(name="alt", kind="echo", requires_key=False),
    }
    settings = settings.model_copy(update={"providers": providers})

    def provider_for(name: str, _profiles: Any, **_kw: Any) -> MockProvider:
        def answer(req: LLMRequest) -> str:
            return translator_responder(req).replace("VI·", f"{name}·")

        return MockProvider(responder=answer)

    monkeypatch.setattr(services.runners, "make_provider", provider_for)
    run = comparing.compare(settings, vid, ["echo:deepseek-flash", "alt:deepseek-flash"])
    verdict = services.pick_compare(settings, vid, run.run_id, "A")
    assert verdict.sides[0].cost_usd > 0 and verdict.sides[1].cost_usd > 0
    marks_a = {x.texts[0][:4] for x in run.lines if x.texts[0]}
    marks_b = {x.texts[1][:4] for x in run.lines if x.texts[1]}
    assert marks_a != marks_b


def test_the_plan_prices_the_chapters_still_to_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read ahead once, but a chapter failed: the comparison reads it again before translating.
    dry, vid = _book(tmp_path)
    services.prescan(dry, vid)
    with open_db(dry.db_path) as conn:
        repo.add_event(conn, volume_id=vid, kind="prescan.done", payload={"map_failed": [1]})
        conn.commit()
    settings = dry.all_on("deepseek", "deepseek-flash")
    plan = comparing.compare_plan(settings, vid, ["ollama:a", "ollama:b"])
    assert plan.needs_prescan and (plan.high_usd or 0) > 0


def test_compare_plan_excludes_translate_from_unpriced_and_bounds_budget(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    # Volume translate model is unpriced, but compare never runs it.
    settings = settings.model_copy(
        update={"translate": ModelChoice(provider="echo", model="unknown-local-x")}
    )
    plan = comparing.compare_plan(settings, vid, [FAST, PRO])
    assert "echo:unknown-local-x" not in plan.unpriced
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    bad = client.post(
        f"/api/v1/volumes/{vid}/compare",
        json={"routes": [FAST, PRO], "budget_usd": 100_001},
    )
    assert bad.status_code == 422
    nan_bad = client.post(
        f"/api/v1/volumes/{vid}/compare",
        json={"routes": [FAST, PRO], "budget_usd": "inf"},
    )
    assert nan_bad.status_code == 422


THIRD = "echo:third-model"


def test_two_to_six_models_are_compared() -> None:
    with pytest.raises(ValueError, match="từ 2 đến 6"):
        services.compare_routes(Settings(), [FAST])
    with pytest.raises(ValueError, match="từ 2 đến 6"):
        services.compare_routes(Settings(), [f"echo:m{n}" for n in range(7)])
    assert len(services.compare_routes(Settings(), [f"echo:m{n}" for n in range(6)])) == 6


@pytest.mark.usefixtures("mocked")
def test_six_models_get_six_sides_and_the_passage_picks_are_counted(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    specs = [FAST, PRO, *(f"echo:m{n}" for n in range(4))]
    seen: list[str] = []
    run = comparing.compare(settings, vid, specs, progress=lambda _f, m: seen.append(m))
    assert run.labels == ["A", "B", "C", "D", "E", "F"] and run.models == sorted(specs)
    assert all(len(x.texts) == 6 for x in run.lines)
    assert {m.split(" ")[0] for m in seen} == {f"{n}/7" for n in range(1, 8)}
    ids = [x.segment_id for x in run.lines]
    verdict = services.pick_compare(
        settings, vid, run.run_id, "C", {ids[0]: "C", ids[1]: "C", ids[2]: "E", 10**6: "A"}
    )
    assert {s.label: s.picks for s in verdict.sides if s.picks} == {"C": 2, "E": 1}
    assert verdict.winner == verdict.sides[2].model
    assert all(s.seconds is not None for s in verdict.sides)


@pytest.mark.usefixtures("mocked")
def test_a_side_the_run_does_not_have_cannot_be_picked(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO])
    line = run.lines[0].segment_id
    with pytest.raises(ValueError, match="không có bản C"):
        services.pick_compare(settings, vid, run.run_id, "C")
    with pytest.raises(ValueError, match="không có bản D"):
        services.pick_compare(settings, vid, run.run_id, "A", {line: "D"})
    assert _events(settings, services.COMPARE_PICK_EVENT) == 0


def test_a_model_that_stops_drops_out_and_the_paid_ones_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(request: LLMRequest) -> str:
        if request.model == "third-model":
            raise AccountError("hết hạn mức gói")
        return _responder(request)

    monkeypatch.setattr(
        services.runners, "make_provider", lambda *_a, **_k: MockProvider(responder=answer)
    )
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, THIRD, PRO])
    assert run.models == sorted([FAST, PRO]) and run.labels == ["A", "B"]
    assert [d.model for d in run.dropouts] == [THIRD] and "hạn mức" in run.dropouts[0].reason
    # With only one left there is nothing to compare: the reason is the job's error.
    with pytest.raises(AccountError):
        comparing.compare(settings, vid, [FAST, THIRD])
    assert _events(settings, services.COMPARE_RUN_EVENT) == 1


@pytest.mark.usefixtures("mocked")
def test_a_model_that_cannot_start_drops_out_and_the_paid_ones_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make = services.runners.make_runner

    def start(choice: ModelChoice, *args: Any, **kwargs: Any) -> LLMRunner:
        if choice.model == "third-model":
            raise LocalServerDownError("Ollama chưa chạy")
        return make(choice, *args, **kwargs)

    monkeypatch.setattr(services.compare, "make_runner", start)
    settings, vid = _book(tmp_path)
    run = comparing.compare(settings, vid, [FAST, PRO, THIRD])
    assert run.models == sorted([FAST, PRO])
    assert [(d.model, d.reason) for d in run.dropouts] == [(THIRD, "Ollama chưa chạy")]


def test_no_model_is_paid_once_too_few_are_left_to_compare(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = []

    def start(choice: ModelChoice, *_args: Any, **_kwargs: Any) -> LLMRunner:
        asked.append(str(choice))
        raise LocalServerDownError("Ollama chưa chạy")

    monkeypatch.setattr(services.compare, "make_runner", start)
    settings, vid = _book(tmp_path)
    with pytest.raises(LocalServerDownError):
        comparing.compare(settings, vid, [FAST, PRO])
    assert len(asked) == 1


@pytest.mark.usefixtures("mocked")
def test_a_comparison_stored_before_there_were_six_is_still_read(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    sides = {
        "A": {"model": PRO, "cost_usd": 0.2, "failed": 1},
        "B": {"model": FAST, "cost_usd": 0.1, "failed": 0},
    }
    with open_db(settings.db_path) as conn:
        chapter = repo.list_chapters(conn, vid)[1]
        line = repo.list_segments(conn, chapter_id=chapter.id)[0].id
        run_id = repo.add_event(
            conn,
            volume_id=vid,
            kind=services.COMPARE_RUN_EVENT,
            payload={
                "chapter_id": chapter.id,
                "chapter": "Chapter One",
                "sides": sides,
                "lines": [[line, "Một.", None]],
            },
        )
        repo.add_event(
            conn,
            volume_id=vid,
            kind=services.COMPARE_PICK_EVENT,
            payload={
                "ref": run_id,
                "choice": "B",
                "winner": FAST,
                "chapter": "Chapter One",
                **sides,
            },
        )
    state = services.compare_state(settings, vid)
    assert state.run is not None and state.run.lines[0].texts == ["Một.", None]
    assert state.run.labels == ["A", "B"] and not state.run.dropouts
    verdict = state.run.verdict
    assert verdict is not None and verdict.winner == FAST and state.series_last == verdict
    assert [(s.label, s.model, s.failed, s.seconds) for s in verdict.sides] == [
        ("A", PRO, 1, None),
        ("B", FAST, 0, None),
    ]


def test_one_model_at_two_efforts_is_two_sides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def answer(req: LLMRequest) -> str:
        return translator_responder(req).replace("VI·", f"{req.thinking}·")

    monkeypatch.setattr(
        services.runners, "make_provider", lambda *_a, **_k: MockProvider(responder=answer)
    )
    settings, vid = _book(tmp_path)
    settings.effort = StepEffort(translate="medium")
    run = comparing.compare(settings, vid, [FAST, FAST, PRO], efforts=["high", "off"])
    assert (run.models, run.efforts) == ([FAST, FAST, PRO], ["high", "off", "medium"])
    # The levels are named before the pick, never beside the version they wrote.
    assert run.verdict is None
    verdict = services.pick_compare(settings, vid, run.run_id, "B")
    wrote = {s.label: s.effort for s in verdict.sides}
    for n, label in enumerate(run.labels):
        assert {str(x.texts[n]).split("·")[0] for x in run.lines if x.texts[n]} == {wrote[label]}
    assert (verdict.winner, verdict.winner_effort) == (verdict.sides[1].model, wrote["B"])


def test_the_plan_prices_each_side_at_its_own_effort(tmp_path: Path) -> None:
    settings, vid = _book(tmp_path)
    settings = settings.all_on("deepseek", "deepseek-flash")  # priced; nothing is called
    settings.effort = StepEffort(spares={"deepseek:deepseek-v4-pro": "low"})
    specs = ["deepseek:deepseek-flash", "deepseek:deepseek-v4-pro"]

    def plan(*efforts: Thinking | None) -> comparing.ComparePlan:
        return comparing.compare_plan(settings, vid, specs, efforts)

    quiet, one, both = plan("off", "off"), plan("low", "off"), plan("low", None)
    assert quiet.high_usd and one.high_usd and both.high_usd
    assert quiet.high_usd < one.high_usd < both.high_usd  # None: the level saved for that model
    assert (quiet.reasoning, one.reasoning) == (False, True)


def test_the_same_model_at_the_same_effort_is_refused() -> None:
    with pytest.raises(ValueError, match="trùng") as err:
        services.compare_routes(Settings(), [FAST, FAST], ["low", "low"])
    found = code_of(err.value)
    assert found is not None and found[0] == "compare_same_model"
    # No level picked is the level the model translates at: both sides would run the same.
    low = Settings(effort=StepEffort(translate="low"))
    pairs: list[list[Thinking | None]] = [[None, "low"], ["low", None], [None, None]]
    for efforts in pairs:
        with pytest.raises(ValueError, match="trùng"):
            services.compare_routes(low, [FAST, FAST], efforts)
    assert len(services.compare_routes(low, [FAST, FAST], [None, "off"])) == 2
    with pytest.raises(ValueError, match="nhiều mức"):
        services.compare_routes(Settings(), [FAST, PRO], ["low", "low", "low"])
