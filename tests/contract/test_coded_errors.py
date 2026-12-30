"""Errors on the main paths reach the app with a stable code and a Vietnamese sentence, not
English text or a Python class name."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub
from support.yf_helpers import fixture_volume

from yomiflow.infra.llm.errors import BudgetExceededError, ProviderError, TransientError
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.app import create_app
from yomiflow.interfaces.web.jobs.manager import JobManager, Outcome, Progress
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub

pytestmark = pytest.mark.contract


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def test_a_busy_volume_is_coded(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path).all_on("echo")
    with (
        services.volume_lock(settings, 1),
        pytest.raises(StoreError) as err,
        services.volume_lock(settings, 1),
    ):
        pass
    assert _code(err.value) == "volume_busy"
    assert "đang được" in str(err.value)


def test_an_exceeded_budget_is_coded() -> None:
    with pytest.raises(BudgetExceededError) as err:
        Budget(1.0, spent_usd=0.99).reserve(0.5)
    assert code_of(err.value) == ("budget_exceeded", {"limit": "1.00"})
    assert "ngân sách" in str(err.value)


def test_a_free_model_is_coded(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "d",
        translate=ModelChoice.parse("openrouter:deepseek/deepseek-chat:free"),
    )
    settings.ensure_dirs()
    with pytest.raises(ProviderError) as err:
        services.translator(settings, 1)
    assert _code(err.value) == "free_model_refused"
    # Reading ahead sends the book as well, with both of its models.
    free = ModelChoice.parse("openrouter:example/model:free")
    for stage in ("prescan_map", "prescan_reduce"):
        with pytest.raises(ProviderError) as err:
            services.prescan(settings.model_copy(update={stage: free}), 1)
        assert _code(err.value) == "free_model_refused"


def test_import_refusals_are_coded(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    art = build_epub(tmp_path / "art.epub", [Chapter("c.xhtml", "", '<p><img src="a.png"/></p>')])
    with pytest.raises(Exception) as err:
        import_epub(conn, art, books_dir=tmp_path / "b", series="S")
    assert _code(err.value) == "no_text"
    _db, conn2, vol = fixture_volume(tmp_path / "f")
    src = repo.get_volume(conn2, vol).source_path
    with pytest.raises(Exception) as dup:
        import_epub(conn2, Path(src), books_dir=tmp_path / "f" / "books", series="Fixture")
    assert code_of(dup.value) == ("already_imported", {"volume": vol, "ordinal": 1})


def test_a_bad_request_body_is_coded(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path).all_on("echo"))
    with TestClient(base_url="http://localhost", app=app) as client:
        reply = client.post("/api/v1/secrets/unlock", json={"wrong": 1})
    body = reply.json()
    assert reply.status_code == 422
    assert (body["code"], body["params"]) == ("invalid_request", {"fields": "password"})
    assert isinstance(body["detail"], list)  # the old shape stays for older clients


def test_a_model_error_in_a_job_has_a_code_and_no_class_name(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def down(_progress: Progress, _cancel: threading.Event) -> Outcome:
        raise TransientError("deepseek transient failure")

    job_id = JobManager(db).start(vol, "translate", down)
    conn = connect(db)
    for _ in range(200):
        job = repo.get_job(conn, job_id)
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.02)
    data = job.outcome_data or {}
    assert (job.outcome, data.get("error_code")) == ("llm_error", "llm_unavailable")
    assert "TransientError" not in str(data.get("detail")) and "TransientError" not in job.message
