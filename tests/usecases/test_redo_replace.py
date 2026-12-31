"""Retranslate chosen lines (job ``segments``, redo-v1) and find/replace over API v1."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _translator(db: Path, mock: MockProvider) -> Translator:
    return Translator(
        db, runner=LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None)), model="mock-model"
    )


def test_redo_asks_only_the_chosen_lines_in_the_replayed_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    _translator(db, MockProvider(responder=translator_responder)).translate_volume(vol)
    segs = {s.plain_text: s for s in repo.list_segments(conn, volume_id=vol)}
    hall = segs["The guild hall smelled of bread."]
    other = segs["Night fell over the river."]
    before_other = repo.get_translations(conn, [other.id])[other.id].text

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith(prompt.REDO_PREFIX):
            return f"[{hall.ordinal}] Hội quán thơm mùi bánh mì."
        raise AssertionError("no scene may be translated again")

    redo = MockProvider(responder=responder)
    stats = _translator(db, redo).fix_lines(vol, {hall.id: ["dịch sát hơn"]}, mode="redo")
    assert len(redo.calls) == 1 and stats.segments_written == 1
    ask = redo.calls[0].messages[-1].content
    assert ask.startswith(f"{prompt.REDO_PREFIX} [{hall.ordinal}]") and "dịch sát hơn" in ask
    trs = repo.get_translations(conn, [hall.id, other.id])
    assert trs[hall.id].text == "Hội quán thơm mùi bánh mì."
    assert trs[other.id].text == before_other  # lines not asked keep their text
    turn = repo.get_scene_turns(conn, [hall.scene_id])[hall.scene_id]
    # The turn stays as sent, so later replays hit the provider's cache (ADR-0005).
    assert "Hội quán" not in turn.response


def _echo_volume(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
    services.translate(settings, vid)  # echo: every line "translated" as its English source
    return settings, vid


def test_retranslate_segments_picks_lines_server_side(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _echo_volume(tmp_path)
    seen: dict[int, list[str]] = {}

    def fake_fix(
        self: Translator, volume_id: int, problems: dict[int, list[str]], *, mode: str
    ) -> RunStats:
        assert mode == "redo"
        seen.update(problems)
        return RunStats()

    monkeypatch.setattr(Translator, "fix_lines", fake_fix)
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, volume_id=vid)
        echo = {i.segment_id for i in repo.list_qa_issues(conn, volume_id=vid) if i.code == "echo"}
        repo.set_human_translation(conn, segment_id=segs[1].id, text="Tay.")
    assert echo  # the echo provider left English lines: QA flagged them
    services.retranslate_segments(settings, vid, [segs[1].id, 99999], note="  ")
    assert seen == {}  # the hand edit is skipped, the foreign id dropped
    services.retranslate_segments(settings, vid, [segs[0].id], issue_code="echo", note="")
    assert set(seen) == ({segs[0].id} | echo) - {segs[1].id}
    assert all(reasons for reasons in seen.values())
    seen.clear()
    services.retranslate_segments(settings, vid, [segs[2].id], note="giữ giọng lạnh")
    assert seen == {segs[2].id: ["giữ giọng lạnh"]}


def _wait(client: TestClient, job_id: int) -> dict[str, object]:
    for _ in range(200):
        row: dict[str, object] = client.get(f"/api/v1/jobs/{job_id}").json()
        if row["status"] not in ("queued", "running"):
            return row
        time.sleep(0.02)
    raise AssertionError("job did not finish")


def test_segments_job_filter_and_replace_api(tmp_path: Path) -> None:
    settings, vid = _echo_volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}"
    flagged = client.get(f"{base}/segments?issue=echo").json()
    assert flagged and all(any(i["code"] == "echo" for i in v["issues"]) for v in flagged)
    assert client.get(f"{base}/segments?status=hand").json() == []
    assert len(client.get(f"{base}/segments?status=machine").json()) == 8
    assert client.get("/api/v1/volumes/999/segments?issue=echo").status_code == 404

    assert client.post(f"{base}/jobs", json={"kind": "segments"}).status_code == 422
    started = client.post(f"{base}/jobs", json={"kind": "segments", "issue": "echo"})
    assert started.status_code == 200
    done = _wait(client, started.json()["job_id"])
    assert done["status"] == "done" and "dịch lại" in str(done["message"])
    assert done["outcome"] == "segments"
    counts = done["outcome_data"]
    assert isinstance(counts, dict) and counts["written"] >= 1 and counts["failed"] == 0

    q = {"find": "river", "replace": "sông", "ignore_case": True}
    preview = client.post(f"{base}/replace/preview", json=q).json()
    assert [m["after"] for m in preview["matches"]] == ["Night fell over the sông."]
    sid = preview["matches"][0]["segment_id"]
    body = {"query": q, "segment_ids": [sid, 1], "lock": True}  # a hand edit, asked for
    applied = client.post(f"{base}/replace/apply", json=body)
    assert applied.json()["applied"] == 1 and applied.json()["preview"]["matches"] == []
    with open_db(settings.db_path) as conn:
        tr = repo.get_translations(conn, [sid])[sid]
    assert tr.text == "Night fell over the sông." and tr.human_locked
    assert client.post(f"{base}/replace/preview", json={"find": ""}).status_code == 422

    # Only a hand edit and an unknown id: nothing is sent, and the job says why.
    body = {"kind": "segments", "segment_ids": [sid, 999_999]}
    skipped = _wait(client, client.post(f"{base}/jobs", json=body).json()["job_id"])
    assert skipped["outcome"] == "segments_skipped"
    assert skipped["outcome_data"] == {"locked": 1, "untranslated": 0, "missing": 1}
    # One line sent beside the hand edit: a redo, even if the model kept its text.
    other = next(v["segment"]["id"] for v in flagged if v["segment"]["id"] != sid)
    stats = services.retranslate_segments(settings, vid, [sid, other])
    assert (stats.segments_sent, stats.skipped_locked) == (1, 1)
    assert client.post("/api/v1/volumes/999/replace/preview", json=q).status_code == 404


def test_cli_replace_and_retranslate_lines(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, vid = _echo_volume(tmp_path)
    data = ["--data-dir", str(settings.data_dir), "--yes"]
    assert cli.main([*data, "replace", str(vid), "River", "sông", "--ignore-case"]) == 0
    assert "1 matches; --apply" in capsys.readouterr().out
    assert cli.main([*data, "replace", str(vid), "river", "sông", "--apply"]) == 0
    assert "1 replaced" in capsys.readouterr().out
    assert cli.main([*data, "retranslate-lines", str(vid)]) == 2


def test_replace_waits_for_a_running_job_and_skips_no_op_matches(tmp_path: Path) -> None:
    settings, vid = _echo_volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    q = {"find": "river", "replace": "river"}  # finds the line but changes nothing
    sid = client.post(f"/api/v1/volumes/{vid}/replace/preview", json=q).json()["matches"][0]
    body = {"query": q, "segment_ids": [sid["segment_id"]]}
    with services.volume_lock(settings, vid):  # a translate/redo run holds the volume
        assert client.post(f"/api/v1/volumes/{vid}/replace/apply", json=body).status_code == 409
    done = client.post(f"/api/v1/volumes/{vid}/replace/apply", json=body).json()
    assert (done["applied"], done["skipped"]) == (0, 1)
    with open_db(settings.db_path) as conn:
        assert not repo.get_translations(conn, [sid["segment_id"]])[sid["segment_id"]].human_locked


def test_redo_accepts_a_short_answer_for_a_long_rejected_line(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    _translator(db, MockProvider(responder=translator_responder)).translate_volume(vol)
    seg = next(
        s for s in repo.list_segments(conn, volume_id=vol) if s.plain_text.startswith("“Good")
    )
    english = "“Good morning,” said Rin. “Did you sleep well, after such a long and tiring day?”"
    repo.write_machine_translation(
        conn, segment_id=seg.id, text=english, origin="llm", model="m", cache_key=None
    )
    redo = MockProvider(responder=lambda _r: f"[{seg.ordinal}] “Chào,” Rin nói.")
    stats = _translator(db, redo).fix_lines(vol, {seg.id: ["còn tiếng Anh"]}, mode="redo")
    assert stats.segments_written == 1
    assert repo.get_translations(conn, [seg.id])[seg.id].text == "“Chào,” Rin nói."


def test_single_line_preview_keeps_current_and_history_until_accepted(tmp_path: Path) -> None:
    settings, vid = _echo_volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    base = f"/api/v1/volumes/{vid}"
    line = client.get(f"{base}/segments?q=river").json()[0]
    sid = line["segment"]["id"]
    url = f"/api/v1/segments/{sid}"
    history = client.get(url + "/attempts").json()
    job = {"kind": "segments", "segment_ids": [sid], "preview": True, "note": "x" * 500}
    assert client.post(base + "/jobs", json=job | {"note": "x" * 501}).status_code == 422
    assert client.post(base + "/jobs", json=job | {"issue": "echo"}).status_code == 422
    result = _wait(client, client.post(base + "/jobs", json=job).json()["job_id"])
    data = result["outcome_data"]
    assert isinstance(data, dict) and data["preview"] == "Night fell over the river."
    assert client.get(url + "/attempts").json() == history
    assert client.get(f"{base}/segments?q=river").json()[0]["translation"] == line["translation"]
    saved = client.put(url, json={"text": "Đêm buông trên sông.", "seen": data["preview"]})
    assert saved.json()["translation"]["human_locked"]
    assert len(client.get(url + "/attempts").json()) == len(history) + 1
    assert (
        _wait(client, client.post(base + "/jobs", json=job).json()["job_id"])["outcome"]
        == "segments_skipped"
    )


def test_malformed_preview_does_not_count_as_a_failed_translation(tmp_path: Path) -> None:
    db, conn, vid = fixture_volume(tmp_path)
    _translator(db, MockProvider(responder=translator_responder)).translate_volume(vid)
    sid = repo.list_segments(conn, volume_id=vid)[0].id
    before = repo.newest_attempts(conn, vid)
    preview: list[str] = []
    engine = _translator(db, MockProvider(responder=lambda _req: "missing line"))
    stats = engine.fix_lines(vid, {sid: ["brief"]}, mode="redo", preview=preview)
    assert not preview and stats.segments_failed == 1
    assert repo.newest_attempts(conn, vid) == before
