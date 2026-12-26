"""Model probe (one fixed line) and style-note presets (ADR-0014)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.style_presets import (
    BUILTIN,
    PresetError,
    delete_preset,
    get_preset,
    list_presets,
    save_preset,
)
from yomiflow.engines.translate import dryrun, prompt
from yomiflow.engines.translate.probe import PROBE_SOURCE, ProbeResult, probe, probe_request
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings, StepEffort
from yomiflow.usecases.library.importing import import_epub


def _probe(reply: str) -> tuple[MockProvider, ProbeResult]:
    mock = MockProvider(responder=lambda _r: reply)
    runner = LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None))
    return mock, probe(runner, "mock-model")


def test_probe_sends_the_real_phase2_prompt_with_one_tagged_line() -> None:
    req = probe_request("m")
    assert req.messages[0].content.startswith(prompt.TRANSLATE_HEADER)
    assert f"[1] {PROBE_SOURCE}" in req.messages[1].content and "<t1>" in PROBE_SOURCE
    assert req.messages[-1].content.startswith("Cảnh 1.") and req.max_output_tokens


def test_probe_reports_format_and_tag_problems() -> None:
    good = "[1] “Cậu lại <t1>trễ</t1> rồi,” Mina gõ vào đồng hồ. “Chuyến tàu cuối không đợi đâu.”"
    mock, result = _probe(good)
    assert len(mock.calls) == 1
    assert result.ok and result.text.startswith("“Cậu lại <t1>trễ</t1>")
    _m, broken = _probe("[1] “Cậu lại trễ rồi,” Mina nói.")
    assert not broken.ok and broken.problem
    _m, chatty = _probe("Sure! Here is the translation: Cậu lại trễ.")
    assert not chatty.ok and "[1]" in chatty.problem


def test_builtin_presets_are_short_and_user_presets_round_trip(tmp_path: Path) -> None:
    assert all(len(p.text) < 600 and p.builtin for p in BUILTIN)
    saved = save_preset(tmp_path, "Của tôi", "  Giọng lạnh lùng.\r\nÍt từ đệm.  ")
    assert saved.text == "Giọng lạnh lùng.\nÍt từ đệm."
    names = [p.name for p in list_presets(tmp_path)]
    assert names[: len(BUILTIN)] == [p.name for p in BUILTIN] and names[-1] == "Của tôi"
    assert get_preset(tmp_path, "Của tôi") == saved
    assert delete_preset(tmp_path, "Của tôi") and not delete_preset(tmp_path, "Của tôi")
    assert get_preset(tmp_path, "hoc-duong") is not None


def _app(tmp_path: Path) -> tuple[Settings, int, TestClient]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    return settings, vid, TestClient(base_url="http://localhost", app=create_app(settings))


def test_probe_api_reports_result_and_logs_the_call(tmp_path: Path) -> None:
    settings, _vid, client = _app(tmp_path)
    res = client.post("/api/v1/probe", json={})
    assert res.status_code == 200
    body = res.json()
    # echo "translates" by copying the source: valid format and tags, so ok.
    assert body["ok"] and body["text"] == PROBE_SOURCE and body["model"].startswith("echo:")
    with open_db(settings.db_path) as conn:
        purposes = [r[0] for r in conn.execute("SELECT purpose FROM llm_call")]
    assert purposes == ["probe"]
    missing = client.post("/api/v1/probe", json={"model": "nosuch:model"}).json()
    assert not missing["ok"] and missing["problem"]


def test_probe_runs_at_the_level_picked_with_room_to_think(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.usecases import services

    settings, _vid, client = _app(tmp_path)
    mock = MockProvider(responder=dryrun.echo_reply)
    monkeypatch.setattr(services.connections, "make_runner", lambda *_a, **_k: LLMRunner(mock))
    settings.effort = StepEffort(translate="low", spares={"echo:b": "medium"})
    for body in ({"thinking": "high"}, {"model": "echo:b"}, {}, {"thinking": "off"}):
        assert client.post("/api/v1/probe", json=body).json()["ok"]
    assert [c.thinking for c in mock.calls] == ["high", "medium", "low", "off"]
    rooms = [c.max_output_tokens or 0 for c in mock.calls]
    assert rooms == sorted(rooms, reverse=True) and rooms[2] > 2 * rooms[3]


def test_probe_reports_a_missing_key_as_the_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.infra.llm.errors import MissingAPIKeyError
    from yomiflow.usecases import services

    settings, _vid, _client = _app(tmp_path)

    def no_key(*_a: object, **_k: object) -> object:
        raise MissingAPIKeyError("no API key for deepseek")

    monkeypatch.setattr(services.connections, "make_runner", no_key)
    res = services.probe_model(settings, "deepseek:deepseek-flash")
    # The error's own words, never a Python class name (trial report 2026-12-18).
    assert not res.ok and res.problem == "no API key for deepseek" and res.cost_usd == 0


def test_style_preset_api_and_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings, vid, client = _app(tmp_path)
    names = [p["name"] for p in client.get("/api/v1/style-presets").json()]
    assert names == [p.name for p in BUILTIN]
    assert client.put("/api/v1/style-presets/riêng", json={"text": "Giọng khô."}).status_code == 200
    assert client.put("/api/v1/style-presets/hoc-duong", json={"text": "x"}).status_code == 422
    rev = client.get(f"/api/v1/volumes/{vid}/bible").json()["revision"]
    url = f"/api/v1/volumes/{vid}/style-presets/riêng/apply"
    assert client.post(url, json={"revision": rev}).status_code == 200
    assert client.post(url, json={"revision": rev}).status_code == 409  # stale revision
    rev = client.get(f"/api/v1/volumes/{vid}/bible").json()["revision"]
    url2 = f"/api/v1/volumes/{vid}/style-presets/hoc-duong/apply"
    assert client.post(url2, json={"revision": rev, "mode": "append"}).status_code == 200
    notes = client.get(f"/api/v1/volumes/{vid}/bible").json()["bible"]["style_notes"]
    assert notes.startswith("Giọng khô.\n\n") and "học đường" in notes
    nope = client.post(f"/api/v1/volumes/{vid}/style-presets/nope/apply", json={"revision": rev})
    assert nope.status_code == 404
    assert client.delete("/api/v1/style-presets/riêng").status_code == 204
    assert client.delete("/api/v1/style-presets/riêng").status_code == 404

    data = ["--data-dir", str(settings.data_dir)]
    assert cli.main([*data, "style", str(vid)]) == 0
    assert "hoc-duong (có sẵn)" in capsys.readouterr().out
    assert cli.main([*data, "style", str(vid), "apply", "ky-ao"]) == 0
    assert cli.main([*data, "style", str(vid), "save", "NUL", "x"]) == 2
    assert cli.main([*data, "style", str(vid), "rm", "../x"]) == 2
    # The CLI reads config.toml, not all_on(): name the offline model so no key is looked up.
    assert cli.main([*data, "--yes", "probe", "--model", "echo:echo"]) == 0
    assert "OK" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv",
    [
        ["--model", "echo:echo", "probe"],  # the global flag before the command
        ["probe", "--model", "echo:echo"],
    ],
)
def test_probe_tries_the_model_the_user_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    # Both spellings must reach the probe: a lost flag would silently try the paid default.
    code = cli.main(["--data-dir", str(tmp_path), "--json", "--yes", *argv])
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (code, result["data"]["model"]) == (0, "echo:echo")


@pytest.mark.parametrize(
    ("name", "text"),
    [("../x", "a"), ("a/b", "a"), ("", "a"), ("ok", "   "), ("ok", "x" * 5000), ("hoc-duong", "a")],
)
def test_bad_presets_are_refused(tmp_path: Path, name: str, text: str) -> None:
    with pytest.raises(PresetError):
        save_preset(tmp_path, name, text)
