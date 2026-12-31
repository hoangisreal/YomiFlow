"""API v1: connections and write-only secrets (ADR-0010, ADR-0011), on serve and on the sidecar."""

import json
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import keyring
import keyring.backends.fail
import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.translate.state import RouteEntry
from yomiflow.infra.llm import keys
from yomiflow.infra.secrets import backend
from yomiflow.infra.secrets.vault import KdfParams
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.sidecar import create_app as create_sidecar
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.watch import JobEvent, JobWatcher
from yomiflow.interfaces.web.routes import events
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings, StepEffort
from yomiflow.usecases.library.importing import import_epub

FAST = KdfParams(memory_kib=64, iterations=1, lanes=1)
KEY = "sk-test-0123456789abcd"
TOKEN = "t" * 64


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    for var in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env from the developer's checkout
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    yield TestClient(base_url="http://localhost", app=create_app(settings))


def _session(client: TestClient) -> None:
    assert client.post("/api/v1/secrets/setup", json={"backend": "session"}).status_code == 200


def test_health_and_connections_list(client: TestClient) -> None:
    assert client.get("/api/v1/health").json()["status"] == "ok"
    conns = {c["id"]: c for c in client.get("/api/v1/connections").json()}
    ds = conns["deepseek"]
    assert (ds["kind"], ds["badge"], ds["status"]) == ("api_key", "✅", "missing_key")
    assert ds["secret"] == {
        "name": "DEEPSEEK_API_KEY",
        "configured": False,
        "source": "missing",
        "backend": None,
        "last4": None,
    }
    assert conns["agy"]["secret"] is None
    assert conns["codex-cli"]["kind"] == "plan_cli"


def test_secret_is_write_only(client: TestClient) -> None:
    _session(client)
    reply = client.put("/api/v1/connections/deepseek/secret", json={"value": f"  {KEY}\n"})
    assert reply.status_code == 200
    assert KEY not in reply.text
    assert reply.json() == {
        "name": "DEEPSEEK_API_KEY",
        "configured": True,
        "source": "store",
        "backend": "session",
        "last4": KEY[-4:],
    }
    assert keys.resolve_key("DEEPSEEK_API_KEY", who="t") == KEY
    for path in ("/api/v1/connections", "/api/v1/connections/deepseek/secret"):
        assert KEY not in client.get(path).text
    gone = client.delete("/api/v1/connections/deepseek/secret").json()
    assert (gone["configured"], gone["source"]) == (False, "missing")


def test_short_secret_shows_no_last4(client: TestClient) -> None:
    _session(client)
    assert (
        client.put("/api/v1/connections/deepseek/secret", json={"value": "sk-12345"}).json()[
            "last4"
        ]
        is None
    )


def test_env_key_stays_after_delete(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    _session(client)
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    info = client.delete("/api/v1/connections/deepseek/secret").json()
    assert (info["configured"], info["source"], info["last4"]) == (True, "env", None)


@pytest.mark.parametrize("value", ["", "   ", "sk-a b-123456", "x" * 5000])
def test_bad_values_are_refused_without_echo(client: TestClient, value: str) -> None:
    _session(client)
    reply = client.put("/api/v1/connections/deepseek/secret", json={"value": value})
    assert reply.status_code == 422
    if value.strip():
        assert value not in reply.text


def test_unknown_or_keyless_connections(client: TestClient) -> None:
    _session(client)
    body = {"value": KEY}
    assert client.get("/api/v1/connections/nope/secret").status_code == 404
    assert client.put("/api/v1/connections/nope/secret", json=body).status_code == 404
    assert client.delete("/api/v1/connections/nope/secret").status_code == 404
    # The entry name comes from the profile only: these cannot touch other entries.
    for conn_id in ("agy", "ollama", "codex-cli", "echo"):
        code = client.put(f"/api/v1/connections/{conn_id}/secret", json=body).status_code
        assert code in {404, 409}, conn_id


def test_no_store_chosen_is_a_conflict(client: TestClient) -> None:
    reply = client.put("/api/v1/connections/deepseek/secret", json={"value": KEY})
    assert reply.status_code == 409
    status = client.get("/api/v1/secrets").json()
    assert (status["choice"], status["open"], status["locked"]) == (None, False, False)


def test_vault_lock_unlock(client: TestClient) -> None:
    root = services.secrets_dir()
    backend.setup(root, "vault", password="correct horse", kdf=FAST)
    keys.set_secret_store(None)  # a fresh serve: vault chosen, not unlocked
    assert client.get("/api/v1/secrets").json()["locked"] is True
    put = client.put("/api/v1/connections/deepseek/secret", json={"value": KEY})
    assert put.status_code == 423
    wrong = client.post("/api/v1/secrets/unlock", json={"password": "nope"})
    assert wrong.status_code == 403
    assert "nope" not in wrong.text
    ok = client.post("/api/v1/secrets/unlock", json={"password": "correct horse"}).json()
    assert (ok["choice"], ok["open"], ok["locked"], ok["vault_exists"]) == (
        "vault",
        True,
        False,
        True,
    )
    assert client.put("/api/v1/connections/deepseek/secret", json={"value": KEY}).status_code == 200
    assert client.post("/api/v1/secrets/lock").json()["locked"] is True
    assert client.get("/api/v1/connections/deepseek/secret").json()["configured"] is False
    # Setup with the existing vault unlocks it (never re-creates) and the key is still there.
    again = client.post(
        "/api/v1/secrets/setup", json={"backend": "vault", "password": "correct horse"}
    )
    assert again.status_code == 200
    assert client.get("/api/v1/connections/deepseek/secret").json()["last4"] == KEY[-4:]


def test_unlock_needs_a_vault_and_a_password(client: TestClient) -> None:
    assert client.post("/api/v1/secrets/unlock", json={"password": "x"}).status_code == 409
    assert client.post("/api/v1/secrets/lock").status_code == 409
    backend.setup(services.secrets_dir(), "vault", password="pw", kdf=FAST)
    assert client.post("/api/v1/secrets/unlock", json={"password": ""}).status_code == 422
    vault_no_pw = client.post("/api/v1/secrets/setup", json={"backend": "vault"})
    assert vault_no_pw.status_code == 422


def test_a_new_vault_needs_eight_characters(client: TestClient) -> None:
    short = client.post("/api/v1/secrets/setup", json={"backend": "vault", "password": "1234567"})
    assert short.status_code == 422
    assert (short.json()["code"], short.json()["params"]) == ("master_password_short", {"min": 8})
    assert client.get("/api/v1/secrets").json()["vault_exists"] is False
    # An existing vault made with a shorter password still opens: the rule is for new ones.
    backend.setup(services.secrets_dir(), "vault", password="pw", kdf=FAST)
    keys.set_secret_store(None)
    again = client.post("/api/v1/secrets/setup", json={"backend": "vault", "password": "pw"})
    assert again.status_code == 200 and again.json()["open"] is True


def test_busy_unlock_is_refused(client: TestClient) -> None:
    backend.setup(services.secrets_dir(), "vault", password="pw", kdf=FAST)
    with services.secret_store._unlock_lock:
        assert client.post("/api/v1/secrets/unlock", json={"password": "pw"}).status_code == 429


def test_unusable_keyring_asks_for_a_choice(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keyring, "get_keyring", keyring.backends.fail.Keyring)
    reply = client.post("/api/v1/secrets/setup", json={})
    assert reply.status_code == 409
    assert client.get("/api/v1/secrets").json()["choice"] is None


def test_foreign_origin_cannot_write_a_secret(client: TestClient) -> None:
    _session(client)
    reply = client.put(
        "/api/v1/connections/deepseek/secret",
        json={"value": KEY},
        headers={"Origin": "http://evil.example"},
    )
    assert reply.status_code == 403


def test_setup_again_keeps_the_session_keys(client: TestClient) -> None:
    _session(client)
    client.put("/api/v1/connections/deepseek/secret", json={"value": KEY})
    for body in ({}, {"backend": "session"}):
        assert client.post("/api/v1/secrets/setup", json=body).status_code == 200
        assert client.get("/api/v1/connections/deepseek/secret").json()["configured"] is True


@pytest.mark.parametrize(
    ("kwargs"),
    [
        {"content": KEY, "headers": {"content-type": "text/plain"}},
        {"json": {"key": KEY}},
        {"json": {"value": [KEY]}},
    ],
)
def test_malformed_body_does_not_echo_the_key(
    client: TestClient, kwargs: dict[str, object]
) -> None:
    _session(client)
    reply = client.put("/api/v1/connections/deepseek/secret", **kwargs)  # type: ignore[arg-type]
    assert reply.status_code == 422
    assert KEY not in reply.text
    assert reply.json()["detail"][0]["loc"]


def test_lock_waits_for_a_running_unlock(client: TestClient) -> None:
    import threading

    backend.setup(services.secrets_dir(), "vault", password="pw", kdf=FAST)
    keys.set_secret_store(None)
    done = threading.Event()

    def lock() -> None:
        services.lock_vault()
        done.set()

    with services.secret_store._unlock_lock:  # an unlock is deriving its key
        locker = threading.Thread(target=lock)
        locker.start()
        assert not done.wait(0.2)  # lock queues behind the unlock instead of racing it
        keys.set_secret_store(backend.open_saved(services.secrets_dir(), password="pw"))
    locker.join(5)
    assert done.is_set() and keys.secret_store() is None


def test_sidecar_serves_v1_behind_the_token(tmp_path: Path) -> None:
    app = create_sidecar(TOKEN, settings=Settings(data_dir=tmp_path / "d"))
    client = TestClient(app, base_url="http://127.0.0.1")  # the WebView's Host; others get 403
    assert client.get("/api/v1/connections").status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/v1/connections", headers=auth).status_code == 200
    assert client.get("/api/v1/secrets", headers=auth).json()["choice"] is None


# ---------------------------------------------------------------- volumes, jobs, events
VolClient = tuple[TestClient, Settings, int]


@pytest.fixture
def vol_client(tmp_path: Path) -> VolClient:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    return client, settings, vid


def test_removed_volumes_are_listed_and_restored(vol_client: VolClient) -> None:
    client, _settings, vid = vol_client
    assert client.get("/api/v1/volumes/removed").json() == []
    assert client.delete(f"/api/v1/volumes/{vid}").status_code == 200
    removed = client.get("/api/v1/volumes/removed").json()
    assert [v["id"] for v in removed] == [vid] and removed[0]["series_name"] == "Fixture"
    assert client.get("/api/v1/volumes").json() == []
    back = client.post(f"/api/v1/volumes/{vid}/restore")
    assert back.status_code == 200 and back.json()["archived_at"] is None
    assert client.get("/api/v1/volumes/removed").json() == []
    again = client.post(f"/api/v1/volumes/{vid}/restore")
    assert (again.status_code, again.json()["code"]) == (409, "volume_not_archived")
    assert client.post(f"/api/v1/volumes/{vid + 99}/restore").status_code == 404


def _wait_job(client: TestClient, job_id: int) -> dict[str, object]:
    for _ in range(200):
        row: dict[str, object] = client.get(f"/api/v1/jobs/{job_id}").json()
        if row["status"] != "running":
            return row
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_volumes_and_summary(vol_client: VolClient) -> None:
    client, _settings, vid = vol_client
    assert [v["id"] for v in client.get("/api/v1/volumes").json()] == [vid]
    summary = client.get(f"/api/v1/volumes/{vid}").json()
    assert summary["volume"]["series_name"] == "Fixture"
    assert summary["segments"] > 0 and summary["translated"] == 0
    assert summary["running_job"] is None and summary["chapters"]
    assert client.get(f"/api/v1/volumes/{vid + 99}").status_code == 404
    # Quick search lists every active volume's chapters in one request.
    chapters = client.get("/api/v1/chapters").json()
    assert [c["id"] for c in chapters] == [c["id"] for c in summary["chapters"]]


def test_the_summary_names_chapters_the_import_could_not_read(vol_client: VolClient) -> None:
    # Review V12: the command line warned at import, the app never did.
    client, settings, vid = vol_client
    assert client.get(f"/api/v1/volumes/{vid}").json()["uncovered"] == []
    gap = {"doc": "OEBPS/Text/c2.xhtml", "missing": 0, "total": 0}
    with open_db(settings.db_path) as conn:
        repo.add_event(conn, volume_id=vid, kind="coverage", payload={"documents": [gap]})
    assert client.get(f"/api/v1/volumes/{vid}").json()["uncovered"] == [gap]


def test_job_lifecycle(vol_client: VolClient) -> None:
    client, _settings, vid = vol_client
    started = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "qa"})
    assert started.status_code == 200
    job_id = started.json()["job_id"]
    row = _wait_job(client, job_id)
    assert (row["status"], row["kind"], row["volume_id"]) == ("done", "qa", vid)
    assert client.post(f"/api/v1/jobs/{job_id}/stop").json()["id"] == job_id  # finished: no-op
    assert client.get("/api/v1/jobs/9999").status_code == 404
    assert client.post("/api/v1/jobs/9999/stop").status_code == 404


def test_job_log_is_paged_and_unknown_job_is_404(vol_client: VolClient) -> None:
    client, settings, vid = vol_client
    with open_db(settings.db_path) as conn:
        job_id = repo.start_job(conn, volume_id=vid, kind="translate")
        for n in range(3):
            repo.update_job(conn, job_id, progress=n / 3, message=f"m{n}", log=True)
    page = client.get(f"/api/v1/jobs/{job_id}/log?limit=2")
    assert page.status_code == 200
    body = page.json()
    assert [e["message"] for e in body["entries"]] == ["m1", "m2"] and body["has_more"] is True
    older = client.get(
        f"/api/v1/jobs/{job_id}/log", params={"before_id": body["entries"][0]["id"], "limit": 2}
    ).json()
    assert [e["message"] for e in older["entries"]] == ["m0"] and older["has_more"] is False
    assert client.get("/api/v1/jobs/9999/log").status_code == 404
    assert client.get(f"/api/v1/jobs/{job_id}/log?limit=0").status_code == 422
    assert client.get(f"/api/v1/jobs/{job_id}/log?limit=501").status_code == 422


def test_job_start_refusals(vol_client: VolClient) -> None:
    client, settings, vid = vol_client
    jobs_url = f"/api/v1/volumes/{vid}/jobs"
    assert client.post(f"/api/v1/volumes/{vid + 99}/jobs", json={"kind": "qa"}).status_code == 404
    assert client.post(jobs_url, json={"kind": "rm -rf"}).status_code == 422
    assert client.post(jobs_url, json={"kind": "scene"}).status_code == 422  # needs scene_id
    with open_db(settings.db_path) as conn:
        repo.archive_volume(conn, vid)
    assert client.post(jobs_url, json={"kind": "qa"}).status_code == 409


@pytest.fixture
def keyless_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> VolClient:
    """A first run: default models (DeepSeek), no key anywhere, no secret store chosen."""
    for var in ("DEEPSEEK_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env from the developer's checkout
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
    return TestClient(base_url="http://localhost", app=create_app(settings)), settings, vid


def test_plan_and_readiness_report_a_missing_key(keyless_client: VolClient) -> None:
    client, settings, vid = keyless_client
    plan = client.get(f"/api/v1/volumes/{vid}/plan").json()
    assert plan["ready"] is False
    missing = {r["stage"]: r for r in plan["not_ready"]}
    # Reading ahead has not run yet: its two models are needed too; the optional fallback isn't.
    assert set(missing) == {"translate", "prescan_map", "prescan_reduce"}
    assert missing["translate"] == {
        "stage": "translate",
        "model": str(settings.translate),
        "connection": "deepseek",
        "label": "DeepSeek API",
        "status": "missing_key",
    }
    ready = client.get("/api/v1/readiness").json()
    assert {r["stage"] for r in ready if r["status"] != "ready"} == set(missing)


def test_job_without_a_key_is_refused_before_it_starts(keyless_client: VolClient) -> None:
    client, settings, vid = keyless_client
    reply = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "pipeline"})
    assert reply.status_code == 409
    assert "deepseek" in reply.json()["detail"] and "Cài đặt" in reply.json()["detail"]
    with open_db(settings.db_path) as conn:
        assert repo.list_jobs(conn, volume_id=vid) == []  # nothing ran, nothing failed later
    # QA calls no model: it still starts.
    assert client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "qa"}).status_code == 200


def test_a_key_makes_the_volume_ready(
    keyless_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _settings, vid = keyless_client
    monkeypatch.setenv("DEEPSEEK_API_KEY", KEY)
    plan = client.get(f"/api/v1/volumes/{vid}/plan").json()
    assert (plan["ready"], plan["not_ready"]) == (True, [])
    assert KEY not in client.get("/api/v1/readiness").text


def test_echo_models_are_always_ready(vol_client: VolClient) -> None:
    client, _settings, vid = vol_client
    assert client.get(f"/api/v1/volumes/{vid}/plan").json()["ready"] is True
    assert all(r["status"] == "ready" for r in client.get("/api/v1/readiness").json())


def test_plan_names_the_model_of_each_stage(vol_client: VolClient) -> None:
    client, settings, vid = vol_client
    models = client.get(f"/api/v1/volumes/{vid}/plan").json()["stage_models"]
    assert models["translate"] == str(settings.translate)
    assert models["review"] == str(services.review_model(settings))
    assert models["refine"] == str(settings.translate)  # default session refine


def test_events_stream_reports_jobs(vol_client: VolClient) -> None:
    client, settings, vid = vol_client
    with open_db(settings.db_path) as conn:
        job_id = repo.start_job(conn, volume_id=vid, kind="translate")  # e.g. a CLI run
    reply = client.get("/api/v1/events?limit=1")
    assert reply.headers["content-type"].startswith("text/event-stream")
    blocks = [b for b in reply.text.split("\n\n") if b.startswith("event: job")]
    payload = json.loads(blocks[0].split("data: ", 1)[1])
    assert payload["job"]["id"] == job_id and payload["volume_cost_usd"] == 0
    assert payload["volume_cost"]["calls"] == 0 and payload["volume_cost"]["cost_usd"] == 0


def test_last_event_is_pushed_through_by_a_ping(
    vol_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """WebKitGTK hands the page the tail of an event only when more bytes follow: a finished job
    stayed "running" until the next heartbeat, 15 s later (trial 2026-12-22)."""
    client, settings, vid = vol_client
    polls: list[int] = []

    class Watcher(JobWatcher):
        def poll(self) -> list[JobEvent]:
            polls.append(1)
            if len(polls) in (1, 4):  # an event, two quiet polls, the event that ends the stream
                with open_db(settings.db_path) as conn:
                    repo.start_job(conn, volume_id=vid, kind="qa")
            return super().poll()

    monkeypatch.setattr(events, "JobWatcher", Watcher)
    monkeypatch.setattr(events, "SSE_POLL_S", 0.01)
    blocks = client.get("/api/v1/events?limit=2").text.split("\n\n")
    kinds = [b.split("\n")[0] for b in blocks if b and not b.startswith("retry")]
    assert kinds == ["event: job", ": ping", "event: job"]  # one ping, not one per poll


def test_watcher_reports_each_change_once(vol_client: VolClient) -> None:
    _client, settings, vid = vol_client
    with open_db(settings.db_path) as conn:
        old = repo.start_job(conn, volume_id=vid, kind="qa")
        repo.update_job(conn, old, status="done")
        watcher = JobWatcher(settings.db_path)
        # Snapshot: a job that finished before we (re)connected is still reported once.
        assert [e.job.id for e in watcher.poll()] == [old]
        assert watcher.poll() == []
        job = repo.start_job(conn, volume_id=vid, kind="translate")
        assert [e.job.id for e in watcher.poll()] == [job]
        assert watcher.poll() == []
        repo.update_job(conn, job, progress=0.5, message="cảnh 1")
        assert [e.job.progress for e in watcher.poll()] == [0.5]
        repo.update_job(conn, job, status="done")
        assert [e.job.status for e in watcher.poll()] == ["done"]
        assert watcher.poll() == []
        quick = repo.start_job(conn, volume_id=vid, kind="qa")
        repo.update_job(conn, quick, status="failed")  # started and ended between two polls
        assert [e.job.status for e in watcher.poll()] == ["failed"]
        assert watcher.poll() == []
        watcher.close()


def test_finish_before_the_first_poll_is_not_lost(vol_client: VolClient) -> None:
    _client, settings, vid = vol_client
    with open_db(settings.db_path) as conn:
        for _ in range(JobWatcher.SNAPSHOT + 5):  # older jobs push it to the snapshot's edge
            repo.update_job(conn, repo.start_job(conn, volume_id=vid, kind="qa"), status="done")
        job = repo.start_job(conn, volume_id=vid, kind="translate")
        watcher = JobWatcher(settings.db_path)
        repo.update_job(conn, job, status="done")  # between connect and the first poll
        events = watcher.poll()
        watcher.close()
    assert len(events) == JobWatcher.SNAPSHOT
    assert events[-1].job.id == job and events[-1].job.status == "done"


def test_events_limit_must_be_positive(vol_client: VolClient) -> None:
    client, _settings, _vid = vol_client
    assert client.get("/api/v1/events?limit=0").status_code == 422


def test_second_manager_keeps_the_first_ones_jobs(vol_client: VolClient) -> None:
    from yomiflow.interfaces.web.jobs.manager import JobManager

    _client, settings, vid = vol_client  # its app (e.g. `yomiflow serve`) owns the data dir
    with open_db(settings.db_path) as conn:
        live = repo.start_job(conn, volume_id=vid, kind="translate")
    JobManager(settings.db_path)  # the desktop sidecar on the same data dir
    with open_db(settings.db_path) as conn:
        assert repo.get_job(conn, live).status == "running"


def test_sidecar_volumes_need_the_token(tmp_path: Path) -> None:
    client = TestClient(
        create_sidecar(TOKEN, settings=Settings(data_dir=tmp_path / "d")),
        base_url="http://127.0.0.1",
    )
    assert client.get("/api/v1/volumes").status_code == 401
    assert client.get("/api/v1/events?limit=1").status_code == 401
    auth = {"Authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/v1/volumes", headers=auth).json() == []


# ---------------------------------------------------------------- model route of a running job
def test_route_without_a_running_job(vol_client: VolClient) -> None:
    client, _settings, vid = vol_client
    view = client.get(f"/api/v1/volumes/{vid}/route").json()
    assert view == {"running": False, "models": ["echo:echo"], "active": None, "pending": None}
    put = client.put(f"/api/v1/volumes/{vid}/route", json={"models": ["echo:b"]})
    assert put.status_code == 409
    assert client.get(f"/api/v1/volumes/{vid + 99}/route").status_code == 404
    assert (
        client.put(f"/api/v1/volumes/{vid + 99}/route", json={"models": ["echo:b"]}).status_code
        == 404
    )


def test_switch_mid_job_applies_at_the_next_scene(
    vol_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, settings, vid = vol_client
    seen: list[dict[str, object]] = []
    refused: list[int] = []

    def progress(_frac: float, _msg: str) -> None:
        if seen:
            return
        url = f"/api/v1/volumes/{vid}/route"
        for bad in ([], ["nope:x"], ["echo:x:free"]):
            refused.append(client.put(url, json={"models": bad}).status_code)
        seen.append(client.put(url, json={"models": ["echo:switched"]}).json())

    watcher = JobWatcher(settings.db_path)
    services.translate(settings, vid, progress=progress)
    assert refused == [422, 422, 422]  # bad input, not "no job running"
    assert seen[0]["running"] is True and seen[0]["pending"] == ["echo:switched"]
    assert seen[0]["active"] == "echo:echo"
    with open_db(settings.db_path) as conn:
        models = {r[0] for r in conn.execute("SELECT model FROM llm_call").fetchall()}
    assert {"echo", "switched"} <= models
    routes = watcher.poll_routes()
    watcher.close()
    assert [(e.volume_id, e.reason, e.model) for e in routes] == [(vid, "user", "echo:switched")]
    # The job is over: the route reads from the config again.
    assert client.get(f"/api/v1/volumes/{vid}/route").json()["running"] is False


def test_switch_spends_from_the_jobs_budget(vol_client: VolClient) -> None:
    _client, settings, vid = vol_client
    eng = services.translator(settings, vid)
    with services.routes._live_route(vid, eng):
        services.switch_route(settings, vid, ["echo:b", "echo:c"])
        assert eng._pending is not None
        assert all(e.runner.budget is eng.route_state().budget for e in eng._pending)


def test_the_first_model_of_a_live_route_thinks_as_in_a_new_run(vol_client: VolClient) -> None:
    _client, settings, vid = vol_client
    settings.effort = StepEffort(translate="low", spares={"echo:b": "high", "echo:c": "medium"})
    eng = services.translator(settings, vid)
    with services.routes._live_route(vid, eng):
        services.switch_route(settings, vid, ["echo:b", "echo:c"])
    assert eng._pending is not None
    assert [e.runner.thinking for e in eng._pending] == ["low", "medium"]


def test_missing_key_is_a_conflict(vol_client: VolClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    _client, settings, vid = vol_client
    eng = services.translator(settings, vid)
    with services.routes._live_route(vid, eng), pytest.raises(services.RouteError) as err:
        services.switch_route(settings, vid, ["deepseek:deepseek-flash"])
    # The app says it in its own language, not "No API key for this model: <Vietnamese>".
    found = code_of(err.value)
    assert found is not None and found[0] == "api_key_missing"


def test_switch_to_a_stopped_local_server_is_a_coded_conflict(
    vol_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm import connections
    from yomiflow.shared.errors import code_of

    monkeypatch.setattr(connections, "listening", lambda _host, _port: False)
    _client, settings, vid = vol_client
    eng = services.translator(settings, vid)
    with services.routes._live_route(vid, eng), pytest.raises(services.RouteError) as err:
        services.switch_route(settings, vid, ["ollama:qwen3:8b"])
    found = code_of(err.value)
    assert found is not None and found[0] == "ai_not_running"


def test_switch_on_a_job_that_just_ended_is_refused(vol_client: VolClient) -> None:
    _client, settings, vid = vol_client
    eng = services.translator(settings, vid)
    real = eng.switch_route

    def end_job_meanwhile(entries: Sequence[RouteEntry]) -> None:
        real(entries)
        services.routes._live.pop(vid)  # the job finishes between lookup and queueing

    eng.switch_route = end_job_meanwhile  # type: ignore[method-assign]
    with services.routes._live_route(vid, eng), pytest.raises(services.RouteError):
        services.switch_route(settings, vid, ["echo:b"])


def test_failing_switch_notice_keeps_the_scene(
    vol_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _client, settings, vid = vol_client

    def broken(*_args: object) -> None:
        raise RuntimeError("disk full")

    monkeypatch.setattr(services.translation, "_record_switch", broken)
    queued: list[bool] = []

    def progress(_frac: float, _msg: str) -> None:
        if not queued:
            services.switch_route(settings, vid, ["echo:other"])
            queued.append(True)

    stats = services.translate(settings, vid, progress=progress)
    assert queued and stats.segments_failed == 0


def test_refine_is_not_switchable(vol_client: VolClient) -> None:
    client, settings, vid = vol_client
    services.translate(settings, vid)
    codes: list[int] = []

    def progress(_frac: float, _msg: str) -> None:
        put = client.put(f"/api/v1/volumes/{vid}/route", json={"models": ["echo:b"]})
        codes.append(put.status_code)

    services.refine(settings, vid, progress=progress, force=True)
    assert codes and set(codes) == {409}


def test_events_stream_carries_route_events(
    vol_client: VolClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    client, settings, vid = vol_client
    with open_db(settings.db_path) as conn:
        repo.start_job(conn, volume_id=vid, kind="translate")  # one job event first
    watching = threading.Event()

    class SignallingWatcher(JobWatcher):
        def __init__(self, db_path: Path) -> None:
            super().__init__(db_path)
            watching.set()

    # The watcher only reports events newer than its starting point: write the route event
    # once it exists (a fixed sleep lost that race on a loaded machine and the stream hung).
    monkeypatch.setattr(events, "JobWatcher", SignallingWatcher)

    def write_route_event() -> None:
        assert watching.wait(10)
        services.routes._record_switch(settings.db_path, vid, "user", "echo:b", ["echo:b"])

    threading.Thread(target=write_route_event).start()
    text = client.get("/api/v1/events?limit=2").text
    route = [b for b in text.split("\n\n") if b.startswith("event: route")]
    assert json.loads(route[0].split("data: ", 1)[1])["model"] == "echo:b"


def test_import_without_series_infers_it_from_the_epub_title(
    client: TestClient, tmp_path: Path
) -> None:
    epub = build_epub(
        tmp_path / "b.epub",
        [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)],
        title="Starfall Academy - Volume 01",  # invented: no real book names in tests
    )
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("b.epub", epub.read_bytes(), "application/epub+zip")},
        data={"series": ""},
    )
    assert r.status_code == 201, r.text
    vols = client.get("/api/v1/volumes").json()
    assert [v["series_name"] for v in vols] == ["Starfall Academy"]


def test_import_reads_or_takes_the_source_language(client: TestClient, tmp_path: Path) -> None:
    body = "<p>「おはよう」とリンは言った。小さな町の朝は静かだった。</p>"
    epub = build_epub(
        tmp_path / "ja.epub", [Chapter("c1.xhtml", "一", body, lang="ja")], language="ja"
    )

    def send(series: str, **extra: str) -> dict[str, object]:
        r = client.post(
            "/api/v1/volumes/import",
            files={"file": ("ja.epub", epub.read_bytes(), "application/epub+zip")},
            data={"series": series, **extra},
        )
        assert r.status_code == 201, r.text
        got: dict[str, object] = r.json()
        return got

    auto = send("A")
    assert auto["source_lang"] == "ja"
    vol = client.get(f"/api/v1/volumes/{auto['volume_id']}").json()
    assert vol["volume"]["source_lang"] == "ja"
    assert send("B", source_lang="en")["source_lang"] == "en"
    bad = client.post(
        "/api/v1/volumes/import",
        files={"file": ("ja.epub", epub.read_bytes(), "application/epub+zip")},
        data={"series": "C", "source_lang": "fr"},
    )
    assert bad.status_code == 422


def test_import_estimate_and_remove_a_volume(client: TestClient, tmp_path: Path) -> None:
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "One", SCENE_BREAK_BODY)])
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("Book.epub", epub.read_bytes(), "application/epub+zip")},
        data={"series": "S", "volume": "2"},
    )
    assert r.status_code == 201, r.text
    got = r.json()
    assert got["chapters"] == 1 and got["segments"] > 0
    vid = got["volume_id"]
    again = client.post(
        "/api/v1/volumes/import",
        files={"file": ("Book.epub", epub.read_bytes(), "application/epub+zip")},
        data={"series": "S"},
    )
    assert again.status_code == 409
    txt = client.post(
        "/api/v1/volumes/import",
        files={"file": ("Novel.txt", b"Chapter 1\n\nHello there.\n", "text/plain")},
        data={"series": "T"},
    )
    assert txt.status_code == 201
    bad = client.post(
        "/api/v1/volumes/import",
        files={"file": ("x.epub", b"not a zip", "application/epub+zip")},
        data={"series": "S"},
    )
    assert bad.status_code == 422 and "EPUB" in bad.json()["detail"]
    est = client.get(f"/api/v1/volumes/{vid}/estimate").json()
    assert est["volume_id"] == vid and est["untranslated_tokens"] > 0
    assert client.get("/api/v1/volumes/999/estimate").status_code == 404
    # A run elsewhere (CLI) holds the volume lock: archiving must wait for it.
    settings = client.app.state.settings  # type: ignore[attr-defined]
    with services.volume_lock(settings, vid):
        assert client.delete(f"/api/v1/volumes/{vid}").status_code == 409
    gone = client.delete(f"/api/v1/volumes/{vid}")
    assert gone.status_code == 200 and gone.json()["archived_at"]
    assert vid not in [v["id"] for v in client.get("/api/v1/volumes").json()]
    assert vid not in {c["volume_id"] for c in client.get("/api/v1/chapters").json()}
    # The size limit applies before the body is read (no Content-Length → refused).
    big = client.post(
        "/api/v1/volumes/import",
        headers={"content-length": str(600 << 20), "content-type": "multipart/form-data; b=x"},
        content=b"",
    )
    assert big.status_code == 413
    assert client.delete(f"/api/v1/volumes/{vid}").status_code == 409  # archived already
    assert client.delete("/api/v1/volumes/999").status_code == 404


def test_a_key_goes_to_the_store_chosen_and_to_no_other(client: TestClient) -> None:
    """The command line chose another one while the app is open."""
    _session(client)
    backend.save_state(services.secrets_dir(), backend.BackendState("vault"))
    seen = client.get("/api/v1/secrets").json()
    assert (seen["choice"], seen["open"], seen["locked"]) == ("vault", False, True)
    put = client.put("/api/v1/connections/deepseek/secret", json={"value": KEY})
    assert put.status_code == 423
    backend.save_state(services.secrets_dir(), backend.BackendState("keyring"))
    assert client.get("/api/v1/secrets").json()["open"] is False
    put = client.put("/api/v1/connections/deepseek/secret", json={"value": KEY})
    assert (put.status_code, put.json()["code"]) == (409, "secret_store_not_open")
    # Chosen here, it is the one from then on.
    assert client.post("/api/v1/secrets/setup", json={"backend": "session"}).json()["open"] is True


@pytest.mark.parametrize("choice", ["vault", "keyring"])
def test_a_provider_moves_only_with_the_chosen_store_open(
    client: TestClient, choice: backend.Backend
) -> None:
    """Its key may be in the store another process chose, and would go to the new host."""
    _session(client)
    url = "/api/v1/providers/mybox"
    old = {"base_url": "https://one.example/v1", "requires_key": True}
    assert client.put(url, json=old).status_code == 200
    backend.save_state(services.secrets_dir(), backend.BackendState(choice))
    moved = client.put(url, json=old | {"base_url": "https://two.example/v1"})
    assert (moved.status_code, moved.json()["code"]) == (409, "provider_key_needs_store")
    conns = {c["id"]: c for c in client.get("/api/v1/connections").json()}
    assert conns["mybox"]["base_url"] == "https://one.example/v1"


def test_interruption_after_live_switch_needs_user_resume(vol_client: VolClient) -> None:
    from yomiflow.infra.llm.errors import NetworkDownError
    from yomiflow.infra.store.errors import StoreError

    _, settings, vid = vol_client
    eng = services.translator(settings, vid)
    with pytest.raises(StoreError, match="model"), services.routes._live_route(vid, eng):
        services.switch_route(settings, vid, ["echo:b"])
        raise NetworkDownError("offline")
