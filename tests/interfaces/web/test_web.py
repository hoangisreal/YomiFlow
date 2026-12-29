"""Guards of the local API app (``yomiflow serve``): loopback Host, same origin, bearer token."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings

TOKEN = "t" * 40


def _client(tmp_path: Path, base: str = "http://127.0.0.1:8765", **kw: Any) -> TestClient:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    return TestClient(base_url=base, app=create_app(settings, **kw))


def test_foreign_hosts_are_refused_with_the_security_headers(tmp_path: Path) -> None:
    # A rebound DNS name reaches 127.0.0.1 with another Host header; it must get nothing.
    r = _client(tmp_path, base="http://evil.example").get("/api/v1/health")
    assert r.status_code == 403
    assert r.headers["x-frame-options"] == "DENY"  # refusals carry the headers too
    ok = _client(tmp_path, base="http://localhost").get("/api/v1/health")
    assert ok.status_code == 200
    assert ok.headers["content-security-policy"].startswith("default-src 'none'")


def test_cross_origin_writes_are_refused_but_reads_and_same_origin_pass(tmp_path: Path) -> None:
    client = _client(tmp_path)
    evil = {"origin": "https://evil.example"}
    # A multipart import needs no CORS preflight, so the Origin check is the CSRF guard.
    r = client.post("/api/v1/volumes/import", headers=evil, files={"file": ("a.epub", b"x")})
    assert r.status_code == 403
    referer = {"referer": "https://evil.example/x"}
    assert client.post("/api/v1/jobs/1/stop", headers=referer).status_code == 403
    assert client.get("/api/v1/volumes", headers=evil).status_code == 200
    same = {"origin": "http://127.0.0.1:8765"}
    assert client.post("/api/v1/jobs/999/stop", headers=same).status_code != 403


def test_an_empty_token_does_not_open_the_api(tmp_path: Path) -> None:
    client = _client(tmp_path, access_token="")
    assert client.get("/api/v1/health").status_code == 401


def test_the_token_guards_every_route_once_set(tmp_path: Path) -> None:
    client = _client(tmp_path, access_token=TOKEN)
    assert client.get("/api/v1/volumes").status_code == 401
    wrong = {"authorization": "Bearer nope"}
    assert client.get("/api/v1/volumes", headers=wrong).status_code == 401
    good = {"authorization": f"Bearer {TOKEN}"}
    assert client.get("/api/v1/volumes", headers=good).status_code == 200
    # The token does not switch off the cross-origin guard.
    evil = {**good, "origin": "https://evil.example"}
    assert client.post("/api/v1/jobs/1/stop", headers=evil).status_code == 403


def test_an_allowed_dev_origin_gets_cors_and_may_write(tmp_path: Path) -> None:
    dev = "http://localhost:5173"
    client = _client(tmp_path, access_token=TOKEN, origins=[dev])
    pre = client.options(
        "/api/v1/volumes",
        headers={
            "origin": dev,
            "access-control-request-method": "GET",
            "access-control-request-headers": "authorization",
        },
    )
    assert pre.status_code == 200 and pre.headers["access-control-allow-origin"] == dev
    r = client.post(
        "/api/v1/jobs/999/stop", headers={"origin": dev, "authorization": f"Bearer {TOKEN}"}
    )
    assert r.status_code != 403 and r.headers["access-control-allow-origin"] == dev


def test_serve_prints_a_fresh_token_and_stays_on_loopback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import uvicorn

    from yomiflow.interfaces import cli

    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(app=app, **kw))
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "serve", "--origin", "http://localhost:5173"]) == 0
    out = capsys.readouterr().out
    token = out.split("Bearer ")[1].split(")")[0]
    assert len(token) >= 32 and f"VITE_API_TOKEN={token}" in out
    assert seen["host"] == "127.0.0.1"
    client = TestClient(base_url="http://127.0.0.1:8765", app=seen["app"])
    assert client.get("/api/v1/volumes").status_code == 401
    good = {"authorization": f"Bearer {token}"}
    assert client.get("/api/v1/volumes", headers=good).status_code == 200
    # A second start mints a new token.
    assert cli.main([*data, "serve"]) == 0
    assert token not in capsys.readouterr().out
    # Off loopback, or a non-loopback browser origin, is refused before anything listens.
    seen.clear()
    assert cli.main([*data, "serve", "--host", "192.168.1.5"]) == 2
    assert cli.main([*data, "serve", "--origin", "https://evil.example"]) == 2
    assert seen == {}
