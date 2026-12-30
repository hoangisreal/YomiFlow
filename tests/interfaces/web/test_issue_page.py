"""The volume page and the issue inbox load a summary and one page of issues, not every line
(it was 10.7 MB for a 1.5M-character book, all of it again after each dismissal)."""

from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.qa import checks, volume_checks
from yomiflow.engines.translate import reviewer
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _volume(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "b.epub",
        [Chapter("a.xhtml", "A", SCENE_BREAK_BODY), Chapter("b.xhtml", "B", SCENE_BREAK_BODY)],
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        first = repo.list_chapters(conn, vid)[0]
        ids = [s.id for s in repo.list_segments(conn, chapter_id=first.id)]
    # Echo "translates" only the first chapter: its lines are flagged as English left over,
    # the second chapter's as untranslated.
    services.translate(settings, vid, chapter_ids=[first.id])
    services.rerun_qa(settings, vid)
    assert ids
    return settings, vid


def test_summary_counts_each_chapter_in_sql(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    with open_db(settings.db_path) as conn:
        first = repo.list_chapters(conn, vid)[0]
        # A dry run's echo is not translated (as volume_progress counts); hand edits are.
        for s in repo.list_segments(conn, chapter_id=first.id):
            repo.set_human_translation(conn, segment_id=s.id, text="Dòng đã dịch.")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    summary = client.get(f"/api/v1/volumes/{vid}").json()
    progress = {p["chapter_id"]: p for p in summary["chapter_progress"]}
    first, second = (c["id"] for c in summary["chapters"])
    assert progress[first]["segments"] == progress[first]["translated"] > 0
    assert progress[second]["segments"] > 0 and progress[second]["translated"] == 0
    assert sum(p["segments"] for p in progress.values()) == summary["segments"]
    every = client.get(f"/api/v1/volumes/{vid}/issues").json()
    second_segs = {
        s["segment"]["id"]
        for s in client.get(f"/api/v1/volumes/{vid}/segments?chapter={second}").json()
    }
    expected_second = sum(
        1 for i in every if i["severity"] != "dev" and i["segment_id"] in second_segs
    )
    assert progress[second]["open_issues"] == expected_second > 0
    assert sum(p["open_issues"] for p in progress.values()) == sum(
        1 for i in every if i["severity"] != "dev" and i["segment_id"] is not None
    )


def test_issue_page_pages_filters_and_counts(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    every = client.get(f"/api/v1/volumes/{vid}/issues").json()
    base = f"/api/v1/volumes/{vid}/issues/page"

    page = client.get(f"{base}?limit=2").json()
    assert page["total"] == len(every) and len(page["items"]) == 2
    assert [i["issue"]["id"] for i in page["items"]] == [i["id"] for i in every[:2]]
    kinds = {k["code"]: k for k in page["kinds"]}
    assert sum(k["issues"] for k in kinds.values()) == len(every)
    assert kinds["untranslated"]["lines"] == len(
        {i["segment_id"] for i in every if i["code"] == "untranslated"}
    )
    # The AI review leaves out lines with no translation, and those the reader wrote.
    echoed = [i for i in every if i["code"] == "echo"]
    others = {i["code"] for i in every} - {"echo", "untranslated"}
    takes = [i for i in every if i["segment_id"] is not None and i["code"] != "untranslated"]
    assert not others & reviewer.VOLUME_DRIFT_CODES and page["resolvable"] == len(takes) > 0
    rows = client.get(f"{base}?limit=2000").json()["items"]
    assert [i["issue"]["id"] for i in rows if i["resolvable"]] == [i["id"] for i in takes]
    mine = echoed[0]["segment_id"]
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE translation SET human_locked = 1 WHERE segment_id = ?", (mine,))
        conn.commit()
    left = client.get(f"{base}?limit=2").json()["resolvable"]
    assert left == len([i for i in takes if i["segment_id"] != mine]) < len(takes)
    item = page["items"][0]
    assert item["line"]["segment"]["id"] == item["issue"]["segment_id"]
    assert "before" in item and "after" in item

    rest = client.get(f"{base}?offset=2&limit=2000").json()
    assert [i["issue"]["id"] for i in rest["items"]] == [i["id"] for i in every[2:]]

    echo = client.get(f"{base}?code=echo").json()
    assert echo["total"] == sum(1 for i in every if i["code"] == "echo") > 0
    assert {i["issue"]["code"] for i in echo["items"]} == {"echo"}
    assert echo["segment_ids"] == sorted(
        {i["segment_id"] for i in every if i["code"] == "echo"},
        key=[i["segment_id"] for i in every].index,
    )
    certain = client.get(f"{base}?group=certain").json()
    assert certain["total"] == sum(1 for i in every if i["severity"] == "error")

    assert client.get(f"{base}?offset=10000").json()["items"] == []
    assert client.get(f"{base}?limit=0").status_code == 422
    assert client.get("/api/v1/volumes/99999/issues/page").status_code == 404


def test_a_line_edited_during_a_recheck_stays_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recheck had read the old text, and put its findings back on the corrected line."""
    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    issues = f"/api/v1/volumes/{vid}/issues"
    line = next(i["segment_id"] for i in client.get(issues).json() if i["code"] == "echo")
    check = volume_checks.unresolved_issues
    edits: list[Future[int]] = []

    editing = threading.Event()

    def edit() -> int:
        editing.set()
        body = {"text": "Rin đi tới hội quán."}
        return client.put(f"/api/v1/segments/{line}", json=body).status_code

    with ThreadPoolExecutor(1) as other, monkeypatch.context() as patch:

        def edited_meanwhile(*args: Any) -> list[Any]:  # every line has been read by now
            if not edits:
                edits.append(other.submit(edit))
                assert editing.wait(10)
                wait(edits, timeout=0.5)
            return check(*args)

        patch.setattr(checks, "unresolved_issues", edited_meanwhile)
        assert client.post(f"/api/v1/volumes/{vid}/qa").status_code == 200
        assert edits[0].result() == 200
    left = client.get(issues).json()
    assert left and line not in [i["segment_id"] for i in left]


def test_checks_that_were_cut_are_not_forgotten_behind_other_jobs(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))

    def ran(*jobs: tuple[str, str]) -> bool:
        with open_db(settings.db_path) as conn:
            for kind, status in jobs:
                job = repo.start_job(conn, volume_id=vid, kind=kind)
                conn.execute("UPDATE job SET status = ? WHERE id = ?", (status, job))
            conn.commit()
        cut = client.get(f"/api/v1/volumes/{vid}").json()["checks_cut"]
        assert isinstance(cut, bool)
        return cut

    assert not ran()  # the command line writes no jobs
    assert ran(("pipeline", "cancelled"))
    # More of them than the summary lists.
    assert ran(*[("notebook-suggest", "done"), ("compare", "failed"), ("prescan", "done")] * 3)
    assert not ran(("qa", "done"))


def test_a_whole_check_after_the_cut_counts_whoever_ran_it(tmp_path: Path) -> None:
    """The series queue leaves no job row here, and the command line none at all."""
    settings, vid = _volume(tmp_path)

    def cut() -> bool:
        return services.volume_summary(settings, vid).checks_cut

    with open_db(settings.db_path) as conn:
        job = repo.start_job(conn, volume_id=vid, kind="pipeline")
        repo.update_job(conn, job, status="cancelled")
        conn.commit()
        line = repo.list_segments(conn, volume_id=vid)[0].id
        checks.run_qa(conn, vid, segment_ids=[line])
    assert cut()
    assert cli.main(["--data-dir", str(settings.data_dir), "qa", str(vid)]) == 0
    assert not cut()
    with open_db(settings.db_path) as conn:
        job = repo.start_job(conn, volume_id=vid, kind="pipeline")
        repo.update_job(conn, job, status="failed")
        conn.commit()
    assert cut()
