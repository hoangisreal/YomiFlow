"""API v1 tests for autonomous AI review settings and review report (ADR-0023)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.engines.translate.core_v2 import available
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def test_review_settings_and_report_api(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [Chapter("ch01.xhtml", "Chapter One", "<p>Hello world.</p>")],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="RevApi")
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    # Default settings.
    got = client.get("/api/v1/settings/review")
    assert got.status_code == 200
    assert got.json() == {
        "refine_mode": "session",
        "auto_review": False,
        "core_v2": False,
        "core_v2_available": available(),
        "review_depth": "sample",
    }

    # Update settings.
    put = client.put(
        "/api/v1/settings/review",
        json={"refine_mode": "editor", "auto_review": True, "review_depth": "whole"},
    )
    assert put.status_code == 200
    assert put.json() == {
        **got.json(),
        "refine_mode": "editor",
        "auto_review": True,
        "review_depth": "whole",
    }
    core = client.put(
        "/api/v1/settings/review", json={**put.json(), "core_v2": True, "core_v2_available": True}
    )
    if available():
        assert core.json()["core_v2"] and settings.core_v2
        assert settings.with_app_settings({"run": {"core_v2": True}}).core_v2
        old = client.put("/api/v1/settings/review", json={"auto_review": True})
        assert old.json()["core_v2"]
    else:
        assert (core.status_code, core.json()["code"]) == (422, "core_v2_unavailable")
        assert not settings.core_v2

    # Empty review report on fresh volume.
    rep = client.get(f"/api/v1/volumes/{vol}/review-report")
    assert rep.status_code == 200
    assert rep.json()["report"] is None
    assert rep.json()["actions"] == []

    # Missing volume returns 404.
    assert client.get("/api/v1/volumes/99999/review-report").status_code == 404


def test_review_readiness_and_plan_local_check_review_model(tmp_path: Path) -> None:
    from yomiflow.interfaces.web.jobs.kinds import start_checked
    from yomiflow.interfaces.web.jobs.manager import JobManager
    from yomiflow.usecases import planning
    from yomiflow.usecases.config import ModelChoice

    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [Chapter("ch01.xhtml", "Chapter One", "<p>Hello world.</p>")],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="ReadyCheck")

    # Translate is local echo, but review points to an unconfigured remote provider.
    mixed = settings.model_copy(
        update={
            "review": ModelChoice(provider="deepseek", model="deepseek-v4-pro"),
            "auto_review": True,
        }
    )
    p = planning.plan(mixed, vol)
    assert p.local is False
    assert p.ready is False
    assert any(r.model.startswith("deepseek:") for r in p.not_ready)

    manager = JobManager(settings.db_path)
    try:
        start_checked(manager, mixed, vol, "auto-review")
    except Exception as exc:
        assert "chưa kết nối AI" in str(exc) or "chưa có khóa API" in str(exc)
    else:
        raise AssertionError("expected ModelNotReadyError when review model is not ready")

    # With echo review model, auto-review job is accepted cleanly by the API.
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    started = client.post(
        f"/api/v1/volumes/{vol}/jobs",
        json={"kind": "auto-review", "characters": [], "segment_ids": []},
    )
    assert started.status_code in (200, 202), started.text
    assert "job_id" in started.json()
