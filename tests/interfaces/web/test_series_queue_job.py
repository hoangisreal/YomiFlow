"""The app's "translate whole series": a series job over services.run_series_queue (ADR-0021)."""

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.errors import BudgetExceededError, ConnectionLostError, NetworkDownError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.manager import SERIES_AUTO, SERIES_QUEUE, JobManager, Outcome
from yomiflow.interfaces.web.jobs.series import series_queue_fn
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import pipeline, planning, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub

Setup = tuple[TestClient, Settings, int, list[int]]


def _setup(tmp_path: Path, settings: Settings, volumes: int = 2) -> Setup:
    settings.ensure_dirs()
    ids = []
    with open_db(settings.db_path) as conn:
        for n in range(1, volumes + 1):
            body = SCENE_BREAK_BODY + f"<p>Extra line of volume {n}.</p>"
            epub = build_epub(
                tmp_path / f"v{n}.epub", [Chapter("c.xhtml", f"C{n}", body)], title=f"V{n}"
            )
            ids.append(
                import_epub(conn, epub, books_dir=settings.books_dir, series="Saga", volume=n)
            )
        series_id = repo.get_volume(conn, ids[0]).series_id
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    return client, settings, series_id, ids


@pytest.fixture
def saga(tmp_path: Path) -> Setup:
    return _setup(tmp_path, Settings(data_dir=tmp_path / "d").all_on("echo"))


def _wait(client: TestClient, job_id: int) -> dict[str, object]:
    for _ in range(400):
        row: dict[str, object] = client.get(f"/api/v1/jobs/{job_id}").json()
        if row["status"] != "running":
            return row
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _manager(client: TestClient) -> JobManager:
    manager = client.app.state.jobs  # type: ignore[attr-defined]
    assert isinstance(manager, JobManager)
    return manager


def test_plan_counts_what_is_left_and_unknown_series_is_404(saga: Setup) -> None:
    client, settings, sid, ids = saga
    plan = client.get(f"/api/v1/series/{sid}/queue/plan").json()
    assert plan["volumes"] == ids and plan["series_name"] == "Saga"
    assert plan["ready"] is True and plan["spent_usd"] == 0 and plan["cap_usd"] == 5.0
    settings.budget_usd = None
    assert client.get(f"/api/v1/series/{sid}/queue/plan").json()["cap_usd"] is None
    assert client.get(f"/api/v1/series/{sid + 99}/queue/plan").status_code == 404
    assert client.post(f"/api/v1/series/{sid + 99}/queue", json={}).status_code == 404
    assert client.post(f"/api/v1/series/{sid}/queue", json={"budget_usd": 0}).status_code == 422


def test_queue_stops_for_review_then_finishes_the_series(saga: Setup) -> None:
    client, settings, sid, (v1, v2) = saga
    started = client.post(f"/api/v1/series/{sid}/queue", json={})
    assert started.status_code == 200 and started.json()["already_running"] is False
    row = _wait(client, started.json()["job_id"])
    # The row points at the volume whose notebook waits, so its page shows the stop too.
    assert (row["status"], row["kind"], row["volume_id"]) == ("done", SERIES_QUEUE, v1)
    assert row["outcome"] == "queue_review"
    assert row["outcome_data"] == {"volume_id": v1, "ordinal": 1, "title": "V1", "translated": 0}
    assert client.post(f"/api/v1/volumes/{v1}/bible/approve").status_code == 200
    row = _wait(client, client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"])
    assert (row["outcome"], row["volume_id"]) == ("queue_review", v2)
    assert row["outcome_data"]["translated"] == 1  # type: ignore[index]
    services.approve_bible(settings, v2)
    row = _wait(client, client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"])
    assert (row["status"], row["outcome"], row["outcome_data"]) == (
        "done",
        "queue_done",
        {"translated": 1},
    )
    assert client.get(f"/api/v1/series/{sid}/queue/plan").json()["volumes"] == []


def test_queue_is_refused_while_a_volume_of_the_series_runs_a_job(saga: Setup) -> None:
    client, settings, sid, (_v1, v2) = saga
    release = threading.Event()

    def hold(_p: object, _c: threading.Event) -> Outcome:
        release.wait(10)
        return Outcome("qa", "0 vấn đề")

    job, _ = _manager(client).start_or_get(v2, "qa", hold)
    try:
        reply = client.post(f"/api/v1/series/{sid}/queue", json={})
        assert reply.status_code == 409
        assert (reply.json()["code"], reply.json()["params"]) == (
            "queue_volume_busy",
            {"ordinal": 2, "title": "V2"},
        )
    finally:
        release.set()
    _wait(client, job)
    with open_db(settings.db_path) as conn:
        kinds = {j.kind for j in repo.list_jobs(conn, volume_id=v2)}
    assert SERIES_QUEUE not in kinds  # nothing started, nothing to fail later


def test_running_queue_blocks_volume_jobs_and_stops_on_cancel(
    saga: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, sid, (v1, v2) = saga
    services.prescan(settings, v1)
    services.approve_bible(settings, v1)
    entered = threading.Event()

    def translate(_s: Settings, _vid: int, *, cancel: threading.Event, **_k: object) -> RunStats:
        entered.set()
        cancel.wait(10)
        raise Cancelled

    monkeypatch.setattr(services.queues, "translate", translate)
    job_id = client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"]
    assert entered.wait(10)
    # Every volume of the series is held, not only the one translating now.
    for vid in (v1, v2):
        refused = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "qa"})
        assert (refused.status_code, refused.json()["code"]) == (409, "series_queue_running")
    assert client.delete(f"/api/v1/volumes/{v2}").status_code == 409
    again = client.post(f"/api/v1/series/{sid}/queue", json={})
    assert again.json() == {"job_id": job_id, "already_running": True}
    assert client.post(f"/api/v1/jobs/{job_id}/stop").status_code == 200
    row = _wait(client, job_id)
    assert (row["status"], row["outcome"], row["volume_id"]) == ("cancelled", "cancelled", v1)
    # The volumes are free again.
    assert client.post(f"/api/v1/volumes/{v2}/jobs", json={"kind": "qa"}).status_code == 200


def test_failed_lines_and_budget_name_the_volume(
    saga: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, sid, (v1, _v2) = saga
    services.prescan(settings, v1)
    services.approve_bible(settings, v1)
    monkeypatch.setattr(services.queues, "translate", lambda *_a, **_k: RunStats(segments_failed=9))
    row = _wait(client, client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"])
    assert (row["status"], row["outcome"]) == ("failed", "queue_failed_lines")
    data = row["outcome_data"]
    assert isinstance(data, dict) and (data["failed"], data["ordinal"]) == (9, 1)

    def broke(*_a: object, **_k: object) -> RunStats:
        raise BudgetExceededError("hết tiền")

    monkeypatch.setattr(services.queues, "translate", broke)
    row = _wait(client, client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"])
    assert (row["status"], row["outcome"], row["volume_id"]) == ("failed", "queue_budget", v1)


@pytest.mark.parametrize("mode", ["pipeline", "auto"])
def test_a_few_failed_lines_are_counted_at_the_end(
    saga: Setup, monkeypatch: pytest.MonkeyPatch, mode: planning.RunMode
) -> None:
    _client, settings, sid, _vols = saga
    result = services.QueueResult(translated=[1, 2], missing=3, open_issues=4)
    monkeypatch.setattr(services, "run_series_queue", lambda *_a, **_k: result)
    monkeypatch.setattr(pipeline, "run_auto_queue", lambda *_a, **_k: result)
    run = series_queue_fn(settings, sid, [], None, lambda _vid: None, mode)
    out = run(lambda _f, _m: None, threading.Event())
    code = "queue_auto_done_missing" if mode == "auto" else "queue_done_missing"
    assert (out.code, out.data["failed"], out.data["translated"]) == (code, 3, 2)


def test_series_budget_is_passed_to_the_queue(saga: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    client, settings, sid, (v1, _v2) = saga
    services.prescan(settings, v1)
    services.approve_bible(settings, v1)
    repo.record_llm_call(
        connect(settings.db_path),
        volume_id=v1,
        purpose="translate.scene",
        provider="p",
        model="m",
        cost_usd=0.5,
    )
    row = _wait(
        client,
        client.post(f"/api/v1/series/{sid}/queue", json={"budget_usd": 0.5}).json()["job_id"],
    )
    assert (row["status"], row["outcome"]) == ("failed", "queue_budget")
    assert row["outcome_data"]["error_code"] == "series_budget_exceeded"  # type: ignore[index]


def test_queue_without_a_key_is_refused_before_it_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env from the developer's checkout
    client, settings, sid, (v1, _v2) = _setup(tmp_path, Settings(data_dir=tmp_path / "d"))
    plan = client.get(f"/api/v1/series/{sid}/queue/plan").json()
    assert plan["ready"] is False
    assert {r["stage"] for r in plan["not_ready"]} == {"translate", "prescan_map", "prescan_reduce"}
    reply = client.post(f"/api/v1/series/{sid}/queue", json={})
    assert reply.status_code == 409
    with open_db(settings.db_path) as conn:
        assert repo.list_jobs(conn, volume_id=v1) == []


def test_cli_queue_is_unchanged_by_the_series_job(saga: Setup) -> None:
    _client, settings, _sid, (v1, _v2) = saga
    result = services.run_queue(settings, "saga")  # typed in another case still finds it
    assert result.waiting_for == v1
    assert "segments_failed" not in result.model_dump()  # --json shape as before


def test_pipeline_queue_progress_names_its_step(saga: Setup) -> None:
    _client, settings, sid, (v1, v2) = saga
    for vid in (v1, v2):
        services.prescan(settings, vid)
        services.approve_bible(settings, vid)
    with open_db(settings.db_path) as conn:
        held = [repo.get_volume(conn, v1)]
    seen: list[str] = []
    run = series_queue_fn(settings, sid, held, None, lambda _vid: None)
    out = run(lambda _frac, message: seen.append(message), threading.Event())
    assert out.code == "queue_done"
    assert seen and all(m.startswith(("1/5 ", "2/5 ")) for m in seen)
    assert any(m.startswith("2/5 ") for m in seen)


def test_queue_translates_only_the_volumes_it_holds(saga: Setup) -> None:
    # A volume imported into the series after the queue started is not held by it, so a volume
    # job may run there: the queue must leave it alone (ADR-0021).
    _client, settings, sid, (v1, v2) = saga
    for vid in (v1, v2):
        services.prescan(settings, vid)
        services.approve_bible(settings, vid)
    with open_db(settings.db_path) as conn:
        held = [repo.get_volume(conn, v1)]
    moved: list[int] = []
    run = series_queue_fn(settings, sid, held, None, moved.append)
    out = run(lambda _f, _m: None, threading.Event())
    assert (out.code, out.data) == ("queue_done", {"translated": 1})
    assert moved == [v1]
    with open_db(settings.db_path) as conn:
        assert repo.get_volume(conn, v2).status != "translated"


def test_a_queue_runs_no_volume_the_cost_was_not_given_for(saga: Setup) -> None:
    client, _settings, sid, (v1, v2) = saga
    url = f"/api/v1/series/{sid}/queue"
    late = client.post(url, json={"volume_ids": [v1]})  # v2 came while the question was open
    assert (late.status_code, late.json()["code"]) == (409, "queue_changed")
    started = client.post(url, json={"volume_ids": [v1, v2]})
    assert started.status_code == 200
    _wait(client, started.json()["job_id"])


def test_a_failed_read_ahead_stops_the_series_job_with_its_code(
    saga: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, sid, (v1, _v2) = saga
    monkeypatch.setattr(services.queues, "prescan_map_failures", lambda *_a: [2, 5])
    monkeypatch.setattr(services.queues, "translate", lambda *_a, **_k: pytest.fail("translated"))
    row = _wait(client, client.post(f"/api/v1/series/{sid}/queue", json={}).json()["job_id"])
    assert (row["status"], row["outcome"], row["volume_id"]) == ("failed", "queue_failed", v1)
    data = row["outcome_data"]
    assert isinstance(data, dict)
    assert (data["error_code"], data["chapters"]) == ("prescan_failed", "2, 5")


def test_plan_and_queue_have_an_automatic_mode(saga: Setup) -> None:
    client, _settings, sid, ids = saga
    plan = client.get(f"/api/v1/series/{sid}/queue/plan", params={"mode": "auto"}).json()
    assert plan["mode"] == "auto" and plan["volumes"] == ids
    assert client.get("/api/v1/series/999/queue/plan", params={"mode": "auto"}).status_code == 404
    assert (
        client.get(f"/api/v1/series/{sid}/queue/plan", params={"mode": "bogus"}).status_code == 422
    )
    assert client.post(f"/api/v1/series/{sid}/queue", json={"mode": "bogus"}).status_code == 422
    started = client.post(f"/api/v1/series/{sid}/queue", json={"mode": "auto"})
    assert started.status_code == 200 and started.json()["already_running"] is False
    row = _wait(client, started.json()["job_id"])
    assert (row["status"], row["kind"]) == ("done", SERIES_AUTO)
    assert row["outcome"] == "queue_auto_done"
    data = row["outcome_data"]
    assert isinstance(data, dict)
    assert data["translated"] == 2 and "open" in data
    assert (
        client.get(f"/api/v1/series/{sid}/queue/plan", params={"mode": "auto"}).json()["volumes"]
        == []
    )


@pytest.mark.parametrize("error", [NetworkDownError, ConnectionLostError])
def test_resumed_series_keeps_the_first_books_warnings(
    saga: Setup, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    _, settings, sid, ids = saga
    with open_db(settings.db_path) as conn:
        volumes = repo.list_volumes(conn, series_id=sid)
    calls: list[object] = []

    def interrupted(*args: object, **kwargs: object) -> services.QueueResult:
        calls.append(kwargs["only"])
        if len(calls) == 1:
            return services.QueueResult(
                translated=[ids[0]],
                failed=ids[1],
                cause=error("offline"),
                open_issues=2,
                to_check=[ids[0]],
                missing=1,
            )
        return services.QueueResult(translated=[ids[1]], open_issues=3)

    class Clock(threading.Event):
        def wait(self, timeout: float | None = None) -> bool:
            return self.is_set()

    monkeypatch.setattr(pipeline, "run_auto_queue", interrupted)
    run = series_queue_fn(settings, sid, volumes, None, lambda _id: None, mode="auto")
    result = run(lambda f, m: None, Clock())
    assert calls == [set(ids), {ids[1]}]
    assert result.code == "queue_auto_done_check"
    assert result.data == {"translated": 2, "open": 5, "books": 1, "failed": 1}
