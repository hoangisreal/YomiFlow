"""What the Monitor screen reads (calls, steps, failed lines, job history) and the report of a run
for a bug report, which must hold nothing from the book, its names or the user's machine."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Character
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


@pytest.fixture
def book(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "data")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "v.epub", [Chapter("c1.xhtml", "The Copper Gate", SCENE_BREAK_BODY)]
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(
            conn, epub, series="Lantern Guild", volume=1, books_dir=settings.books_dir
        )
        series = repo.get_volume(conn, vid).series_id
        bible = load_bible(conn, series)
        bible.characters.append(Character(id="maren", name="Maren Voss", name_vi="Ma-ren"))
        save_bible(conn, series, bible)
    return settings, vid


def _job(conn: sqlite3.Connection, vid: int, start: str, end: str | None, **values: str) -> int:
    job = repo.start_job(conn, volume_id=vid, kind=values.pop("kind", "pipeline"))
    conn.execute(
        "UPDATE job SET started_at = ?, finished_at = ?, status = ? WHERE id = ?",
        (start, end, "running" if end is None else "failed", job),
    )
    return job


def _call(conn: sqlite3.Connection, vid: int, at: str, **values: object) -> None:
    row = {
        "volume_id": vid,
        "purpose": "translate.scene",
        "provider": "p",
        "model": "m",
        "created_at": at,
        "input_tokens": 100,
        "cache_hit_tokens": 80,
        "output_tokens": 10,
        "latency_ms": 1500,
        **values,
    }
    marks = ", ".join("?" * len(row))
    conn.execute(f"INSERT INTO llm_call ({', '.join(row)}) VALUES ({marks})", tuple(row.values()))


def _at(minute: int) -> str:
    return f"2026-12-24T10:{minute:02}:00.000Z"


def test_a_job_lists_the_calls_of_its_own_time_and_volume(book: tuple[Settings, int]) -> None:
    settings, vid = book
    with open_db(settings.db_path) as conn:
        job = _job(conn, vid, _at(10), _at(20))
        chapter = repo.list_chapters(conn, vid)[0]
        other = conn.execute(
            "INSERT INTO volume (series_id, ordinal, title, source_path, source_sha256) "
            "SELECT series_id, 2, 'Second', source_path, 'x' FROM volume WHERE id = ?",
            (vid,),
        ).lastrowid
        assert other is not None
        for minute, values in (
            (9, {}),
            (11, {"chapter_id": chapter.id}),
            (12, {"error": "AccountError", "error_code": "llm_http_402", "output_tokens": 0}),
            (13, {}),
            (21, {}),
        ):
            _call(conn, vid, _at(minute), **values)
        _call(conn, other, _at(14))
        queue = _job(conn, vid, _at(10), None, kind="series-auto")

    page = services.job_calls(settings, job, limit=2)
    assert [c.created_at for c in page.calls] == [_at(13), _at(12)] and page.has_more
    rest = services.job_calls(settings, job, before_id=page.calls[-1].id)
    assert [c.chapter for c in rest.calls] == [chapter.ordinal] and not rest.has_more
    assert (page.totals.calls, page.totals.failed, page.totals.cache_hit_tokens) == (3, 1, 240)
    [bad] = services.job_calls(settings, job, failed=True).calls
    assert bad.error_code == "llm_http_402"
    # A queue moves from volume to volume, and this one still runs.
    assert services.job_calls(settings, queue).totals.calls == 5

    [step] = planning.step_costs(settings, vid)
    assert (step.step, step.calls, step.failed, step.seconds) == ("translate", 5, 1, 7.5)
    assert (step.input_tokens, step.cache_hit_tokens, step.output_tokens) == (500, 400, 40)


def test_job_history_pages_back_through_every_volume(book: tuple[Settings, int]) -> None:
    settings, vid = book
    with open_db(settings.db_path) as conn:
        ids = [_job(conn, vid, _at(n), _at(n + 1)) for n in range(3)]
    first = services.job_history(settings, limit=2)
    assert [j.id for j in first.jobs] == [ids[2], ids[1]] and first.has_more
    rest = services.job_history(settings, before_id=ids[1], limit=2)
    assert [j.id for j in rest.jobs] == [ids[0]] and not rest.has_more


def test_a_failed_line_comes_with_its_tries(book: tuple[Settings, int]) -> None:
    settings, vid = book
    with open_db(settings.db_path) as conn:
        first, second = repo.list_segments(conn, volume_id=vid)[:2]
        for error in ("[1] thiếu đoạn này", "unknown placeholder t1"):
            repo.record_attempt(
                conn,
                segment_id=first.id,
                text="",
                origin="llm",
                model="m",
                cache_key=None,
                valid=False,
                error=error,
            )
        repo.set_human_translation(conn, segment_id=second.id, text="Đã dịch.")
    [line] = services.failed_lines(settings, vid)
    assert (line.segment_id, line.chapter) == (first.id, "The Copper Gate")
    assert line.source == first.source_text and not line.has_old_text
    assert [t.error for t in line.tries] == ["unknown placeholder t1", "[1] thiếu đoạn này"]


def test_a_report_names_the_fault_and_nothing_of_the_book(
    book: tuple[Settings, int], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    settings, vid = book
    home = tmp_path / "home" / "someone"
    monkeypatch.setattr(Path, "home", lambda: home)
    downloads = tmp_path / "Downloads"
    monkeypatch.setattr(services.exports, "downloads_dir", lambda: downloads)
    key = "sk-" + "a1B2" * 10
    with open_db(settings.db_path) as conn:
        job = _job(conn, vid, _at(10), _at(20))
        repo.update_job(conn, job, message="2/5 Dịch: chương “The Copper Gate” cảnh 3/9", log=True)
        repo.update_job(
            conn, job, outcome="error", outcome_data={"chapter": "The Copper Gate", "failed": 3}
        )
        _call(
            conn,
            vid,
            _at(11),
            error="ProviderError",
            error_code="llm_http_403",
            error_detail=f"p: HTTP 403 for someone@example.org key {key}: Maren Voss said 'Run!'",
        )
        seg = repo.list_segments(conn, volume_id=vid)[0]
        repo.record_attempt(
            conn,
            segment_id=seg.id,
            text="",
            origin="llm",
            model="m",
            cache_key=None,
            valid=False,
            error='còn tiếng Anh: "over the wall"',
        )
    since = services.monitor._local(_at(12))
    engine = "yomiflow.engines.translate.engine"
    (services.logs_dir(settings) / "desktop.log").write_text(
        "\n".join(
            [
                f"{since} INFO {engine}:10: all is well",
                f"{since} WARNING {engine}:320: Thiếu thuật ngữ đã chốt: Emberfall → Thành Tro",
                f"{since} WARNING {engine}:415: nói: “…“Run” because the girl stabs him in it”",
                f"{since} WARNING yomiflow.usecases.library.importing:9: OEBPS/Other_Book.xhtml",
                f"{since} ERROR {engine}:447: chương 1 thất bại",
                "Traceback (most recent call last):",
                f'  File "{home / "yomiflow" / "engine.py"}", line 447, in work',
                '    raise ValueError("bad reply")',
                "yomiflow.infra.llm.errors.ProviderError: maren: “Open the gate”",
                "  input_value='Open the gate', input_type=str",
                "美咲は言った",
                f"{services.monitor._local(_at(30))} ERROR yomiflow.usecases.x:1: another run",
            ]
        ),
        encoding="utf-8",
    )

    saved = services.save_report(settings, job)
    assert Path(saved.path) == downloads / f"YomiFlow-report-{job}.txt"
    text = Path(saved.path).read_text(encoding="utf-8")
    for kept in (
        "llm_http_403 HTTP 403",
        f"WARNING {engine}:320\n",
        f"ERROR {engine}:447\n  engine.py:447 work\n  yomiflow.infra.llm.errors.ProviderError\n",
        "1 x còn tiếng Anh\n",
        "2/5 3/9",
        "'failed': 3",
    ):
        assert kept in text, kept
    secrets = "Copper Lantern Maren maren Voss gate wall Run someone Tobin 美咲 Emberfall Tro stabs"
    for secret in (*secrets.split(), "Other_Book", "bad reply", key, "all is well", "usecases.x"):
        assert secret not in text, secret
    # A second report keeps the first.
    assert services.save_report(settings, job).path != saved.path


def test_a_report_names_only_models_of_built_in_providers(tmp_path: Path) -> None:
    path = r"C:\Users\someone\models\Secret Tale.gguf"
    own = ProviderProfile(name="mine", kind="openai", base_url="https://x.example/v1")
    settings = Settings(data_dir=tmp_path, providers={**PRESETS, "mine": own})
    named = services.monitor._model
    assert named(settings, "deepseek", "deepseek-chat") == "deepseek:deepseek-chat"
    assert named(settings, "openrouter", "maker/model-1:beta") == "openrouter:maker/model-1:beta"
    assert named(settings, "deepseek", path) == "deepseek"
    assert named(settings, "ollama", path) == "local"
    assert named(settings, "mine", "secret-tale") == named(settings, "gone", "x") == "custom"


def test_the_monitor_api(book: tuple[Settings, int], monkeypatch: pytest.MonkeyPatch) -> None:
    settings, vid = book
    monkeypatch.setattr(services.exports, "downloads_dir", lambda: settings.data_dir / "Downloads")
    with open_db(settings.db_path) as conn:
        job = _job(conn, vid, _at(10), _at(20))
        _call(conn, vid, _at(11))
    with TestClient(base_url="http://localhost", app=create_app(settings)) as client:
        assert [j["id"] for j in client.get("/api/v1/jobs").json()["jobs"]] == [job]
        page = client.get(f"/api/v1/jobs/{job}/calls").json()
        assert len(page["calls"]) == page["totals"]["calls"] == 1
        assert client.get(f"/api/v1/volumes/{vid}/failed-lines").json() == []
        assert client.post(f"/api/v1/jobs/{job}/report").json()["path"].endswith(f"-{job}.txt")
        for path in ("/api/v1/jobs/99/calls", "/api/v1/volumes/99/failed-lines"):
            assert client.get(path).status_code == 404
        assert client.post("/api/v1/jobs/99/report").status_code == 404
