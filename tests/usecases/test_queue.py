"""Translate a whole series in volume order: Phase 1, wait for bible approval, Phase 2."""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import translator_responder

from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.llm.errors import ProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import code_of
from yomiflow.usecases import pipeline, planning, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _series(tmp_path: Path, volumes: int = 2) -> tuple[Settings, list[int]]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    ids = []
    for n in range(1, volumes + 1):
        body = SCENE_BREAK_BODY + f"<p>Extra line of volume {n}.</p>"
        epub = build_epub(
            tmp_path / f"v{n}.epub", [Chapter("c.xhtml", f"C{n}", body)], title=f"V{n}"
        )
        ids.append(import_epub(conn, epub, books_dir=settings.books_dir, series="Saga", volume=n))
    return settings, ids


def _status(settings: Settings, vid: int) -> str:
    return repo.get_volume(connect(settings.db_path), vid).status


def test_queue_stops_at_each_unapproved_bible_and_resumes_in_order(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    first = services.run_queue(settings, "Saga")
    assert first.waiting_for == v1 and first.translated == []
    assert _status(settings, v1) == "prescanned"  # Phase 1 ran, Phase 2 did not
    assert _status(settings, v2) == "imported"  # later volumes wait: they inherit v1's bible
    conn = connect(settings.db_path)
    assert services.approve_bible(settings, v1) is True
    second = services.run_queue(settings, "Saga")
    assert second.translated == [v1] and second.waiting_for == v2
    assert _status(settings, v1) == "translated" and _status(settings, v2) == "prescanned"
    services.approve_bible(settings, v2)
    third = services.run_queue(settings, "Saga")
    assert third.translated == [v2] and third.waiting_for is None and third.failed is None
    assert _status(settings, v2) == "translated"
    # nothing left: running it again does nothing and costs nothing
    calls = conn.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0]
    again = services.run_queue(settings, "Saga")
    assert again.translated == [] and again.waiting_for is None
    assert connect(settings.db_path).execute("SELECT COUNT(*) FROM llm_call").fetchone()[0] == calls


def test_auto_approve_runs_the_whole_series_unattended(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    result = services.run_queue(settings, "Saga", auto_approve=True)
    assert result.translated == [v1, v2] and result.waiting_for is None
    assert _status(settings, v1) == _status(settings, v2) == "translated"


def test_a_phase1_rerun_withdraws_the_approval(tmp_path: Path) -> None:
    settings, (v1, _v2) = _series(tmp_path)
    services.run_queue(settings, "Saga")
    services.approve_bible(settings, v1)
    conn = connect(settings.db_path)
    assert repo.bible_approved(conn, v1)
    # A real Phase 1 rerun changed the bible after it was approved (an echo rerun leaves a
    # notebook alone, so stand in for a paid one).
    repo.add_event(conn, volume_id=v1, kind="prescan.done", payload={})
    assert not repo.bible_approved(conn, v1)
    assert services.run_queue(settings, "Saga").waiting_for == v1


def test_archived_volumes_and_unknown_series_are_handled(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    conn = connect(settings.db_path)
    repo.archive_volume(conn, v2)
    result = services.run_queue(settings, "Saga", auto_approve=True)
    assert result.translated == [v1]
    from yomiflow.infra.store.errors import StoreError

    with pytest.raises(StoreError, match="không có bộ truyện"):
        services.run_queue(settings, "Nope")


def test_a_series_budget_caps_the_whole_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before: the cap was per volume only; a ten-volume series could spend ten caps.
    settings, (v1, v2) = _series(tmp_path)
    settings = settings.model_copy(update={"budget_usd": 2.0})
    conn = connect(settings.db_path)
    repo.record_llm_call(
        conn, volume_id=v1, purpose="translate.scene", provider="p", model="m", cost_usd=0.25
    )
    caps: list[float | None] = []

    def translate(s: Settings, vid: int, **_k: object) -> RunStats:
        caps.append(s.budget_usd)
        repo.record_llm_call(
            connect(s.db_path),
            volume_id=vid,
            purpose="translate.scene",
            provider="p",
            model="m",
            cost_usd=0.5,
        )
        return RunStats()

    monkeypatch.setattr(services.queues, "translate", translate)
    result = services.run_queue(settings, "Saga", auto_approve=True, series_budget_usd=1.0)
    # Volume 1 may spend what the series has left (0.75 on top of its 0.25), below its own 2.0;
    # volume 2 then finds 0.25 left of the series' 1.0.
    assert caps == [pytest.approx(1.0), pytest.approx(0.25)]
    assert result.translated == [v1, v2]
    third = tmp_path / "v3.epub"
    build_epub(third, [Chapter("c.xhtml", "C3", SCENE_BREAK_BODY)], title="V3")
    import_epub(conn, third, books_dir=settings.books_dir, series="Saga", volume=3)
    stopped = services.run_queue(settings, "Saga", auto_approve=True, series_budget_usd=1.0)
    assert stopped.failed is not None and stopped.translated == []
    assert type(stopped.cause).__name__ == "BudgetExceededError"
    data = ["--data-dir", str(settings.data_dir), "--dry-run"]
    assert cli.main([*data, "queue", "Saga", "--auto-approve", "--series-budget", "1"]) == 4
    assert "series" in capsys.readouterr().err


def test_a_series_has_one_queue_at_a_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # The other process holds the lock of the volume it is on, not of the next ones: a second
    # queue went on there with the same money left.
    settings, (v1, _v2) = _series(tmp_path)
    sid = repo.get_volume(connect(settings.db_path), v1).series_id
    asked: list[object] = []

    def translate(*_a: object, **_k: object) -> RunStats:
        for second in (services.run_series_queue, pipeline.run_auto_queue):
            with pytest.raises(StoreError) as refused:
                second(settings, sid, series_budget_usd=1.0)
            asked.append((code_of(refused.value) or ("",))[0])
        data = ["--data-dir", str(settings.data_dir), "--dry-run"]
        asked.append(cli.main([*data, "queue", "Saga", "--auto-approve"]))
        return RunStats()

    monkeypatch.setattr(services.queues, "translate", translate)
    result = services.run_queue(settings, "Saga", auto_approve=True, series_budget_usd=1.0)
    assert len(result.translated) == 2  # free again after each: the first one goes on
    assert asked[:2] == ["series_queue_busy"] * 2 and asked[2] != 0


def test_cli_queue_and_approve(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings, (v1, v2) = _series(tmp_path)
    data = ["--data-dir", str(settings.data_dir), "--dry-run"]
    assert cli.main([*data, "queue", "Saga"]) == 3  # waiting for approval
    assert f"đang chờ duyệt sổ tay của tập {v1}" in capsys.readouterr().out
    assert cli.main([*data, "approve", str(v1)]) == 0
    assert cli.main([*data, "approve", str(v1)]) == 0  # idempotent
    capsys.readouterr()
    assert cli.main([*data, "queue", "Saga", "--auto-approve"]) == 0
    assert "translated volumes: " in capsys.readouterr().out
    assert _status(settings, v2) == "translated"


def _with_edges(settings: Settings, vid: int) -> None:
    from yomiflow.content.bible.io import load_bible, save_bible
    from yomiflow.content.bible.model import Character, Edge

    conn = connect(settings.db_path)
    vol = repo.get_volume(conn, vid)
    bible = load_bible(conn, vol.series_id)
    bible.characters += [Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")]
    bible.edges.append(
        Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", source_volume=vol.ordinal)
    )
    save_bible(conn, vol.series_id, bible)


def test_a_real_review_confirms_edges_and_later_reduces_see_them(tmp_path: Path) -> None:
    from yomiflow.content.bible.io import load_bible
    from yomiflow.content.bible.model import established_edges

    settings, (v1, _v2) = _series(tmp_path)
    services.prescan(settings, v1)
    _with_edges(settings, v1)
    services.approve_bible(settings, v1)
    conn = connect(settings.db_path)
    bible = load_bible(conn, repo.get_volume(conn, v1).series_id)
    assert [e.status for e in bible.edges] == ["confirmed"]
    # Volume 2's reduce is told what earlier volumes settled; volume 1's own rerun is not.
    assert established_edges(bible, 2) == ["- Rin → Tomo: tớ/cậu [confirmed]"]
    assert established_edges(bible, 1) == []


def test_unattended_approval_confirms_nothing(tmp_path: Path) -> None:
    from yomiflow.content.bible.io import load_bible

    settings, (v1,) = _series(tmp_path, volumes=1)
    services.prescan(settings, v1)
    _with_edges(settings, v1)
    services.run_queue(settings, "Saga", auto_approve=True)
    conn = connect(settings.db_path)
    bible = load_bible(conn, repo.get_volume(conn, v1).series_id)
    assert [e.status for e in bible.edges] == ["proposed"]


def test_approve_over_the_api(tmp_path: Path) -> None:
    from yomiflow.content.bible.io import load_bible

    settings, (v1, _v2) = _series(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    services.prescan(settings, v1)
    assert client.post(f"/api/v1/volumes/{v1}/bible/approve").status_code == 200
    conn = connect(settings.db_path)
    bible = load_bible(conn, repo.get_volume(conn, v1).series_id)
    assert all(e.status != "proposed" for e in bible.edges)
    assert client.post("/api/v1/volumes/999/bible/approve").status_code == 404


class _ReadAhead:
    """Stands in for the models: chapter two's map fails while ``broken``."""

    def __init__(self) -> None:
        self.broken = True
        self.mapped: list[str] = []

    def __call__(self, request: LLMRequest) -> str:
        user = request.messages[-1].content
        if request.messages[0].content.startswith("TASK: map"):
            chapter = "two" if "Chapter Two" in user else "one"
            if chapter == "two" and self.broken:
                raise ProviderError("odd", 418)
            self.mapped.append(chapter)
        return translator_responder(request)


def _half_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Settings, int, _ReadAhead]:
    models = _ReadAhead()
    provider = MockProvider(responder=models)
    monkeypatch.setattr(
        services.phase1, "make_runner", lambda *_a, **_k: LLMRunner(provider, budget=Budget(None))
    )
    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "v.epub",
        [
            Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY),
            Chapter("c2.xhtml", "Chapter Two", SCENE_BREAK_BODY),
        ],
    )
    conn = connect(settings.db_path)
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Saga", volume=1)
    return settings, vid, models


@pytest.mark.parametrize("auto_approve", [True, False])
def test_queue_never_translates_with_a_partial_notebook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auto_approve: bool
) -> None:
    # The one-button run refuses this ("a partial bible would translate names and pronouns
    # wrong"); the queue paid for the whole volume with it.
    settings, vid, _models = _half_read(tmp_path, monkeypatch)
    monkeypatch.setattr(services.queues, "translate", lambda *_a, **_k: pytest.fail("translated"))
    result = services.run_queue(settings, "Saga", auto_approve=auto_approve)
    assert (result.failed, result.translated, result.waiting_for) == (vid, [], None)
    assert result.cause is not None
    assert code_of(result.cause) == ("prescan_failed", {"chapters": "2"})
    assert "chương 2" in result.error and "chạy lại" in result.error


def test_queue_retries_only_the_failed_chapter_and_asks_for_a_new_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid, models = _half_read(tmp_path, monkeypatch)
    translated: list[int] = []

    def translate(_s: Settings, volume_id: int, **_k: object) -> RunStats:
        translated.append(volume_id)
        return RunStats()

    monkeypatch.setattr(services.queues, "translate", translate)
    services.prescan(settings, vid)
    services.approve_bible(settings, vid)  # the reader approved the notebook of half the book
    models.broken = False
    models.mapped.clear()
    result = services.run_queue(settings, "Saga")
    assert models.mapped == ["two"]  # chapter one's facts were already paid for
    # The notebook grew after it was approved: it is reviewed again before anything is paid.
    assert result.waiting_for == vid and translated == []
    services.approve_bible(settings, vid)
    assert services.run_queue(settings, "Saga").translated == [vid]
    assert models.mapped == ["two"]


def test_auto_queue_runs_the_whole_pipeline_including_translated_volumes(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, v1).series_id
    # Pipeline queue translates only: no AI review was recorded, so automatic mode has work.
    services.run_queue(settings, "Saga", auto_approve=True)
    assert services.queue_volumes(settings, sid, mode="pipeline") == []
    todo = services.queue_volumes(settings, sid, mode="auto")
    assert [v.id for v in todo] == [v1, v2]
    result = pipeline.run_auto_queue(settings, sid)
    assert result.translated == [v1, v2] and result.waiting_for is None and result.failed is None
    assert services.queue_volumes(settings, sid, mode="auto") == []


def test_auto_queue_writes_the_book_an_earlier_run_could_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, (v1, v2) = _series(tmp_path)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, v1).series_id

    def open_in_a_reader(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "Permission denied", "Saga - T01 (vi).epub")

    with monkeypatch.context() as m:
        m.setattr(services, "export", open_in_a_reader)
        assert pipeline.run_auto_queue(settings, sid).failed == v1
    assert not list(settings.out_dir.glob("*.epub"))
    # The review rewrote a line after the editing pass, which would edit that scene again.
    with open_db(settings.db_path) as conn:
        audited = repo.latest_event(conn, volume_id=v1, kind="review.audit") or {}
        line = repo.list_segments(conn, volume_id=v1)[0]
        conn.execute(
            "UPDATE translation SET text = text || ' ', updated_at = ? WHERE segment_id = ?",
            (audited["ran_at"], line.id),
        )
        before = repo.volume_cost(conn, v1).calls
    plan = planning.plan(settings, v1, mode="auto")
    assert (plan.high_usd, plan.high_minutes) == (0.0, 0.0)
    assert pipeline.run_auto_queue(settings, sid).translated == [v1, v2]
    with open_db(settings.db_path) as conn:
        assert repo.volume_cost(conn, v1).calls == before  # only the book was left to do
    assert len(list(settings.out_dir.glob("*.epub"))) == 2


def test_a_finished_volume_whose_book_is_gone_gets_only_its_book_again(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, v1).series_id

    def left(at: Settings = settings) -> list[int]:
        todo = [v.id for v in services.queue_volumes(at, sid, mode="auto")]
        for vid in (v1, v2):  # the page offers the book exactly while the queue counts it
            assert services.last_export(at, vid)[0].downloadable == (vid not in todo)
            assert planning.plan(at, vid, mode="auto").export_only
        return todo

    pipeline.run_auto_queue(settings, sid)
    with open_db(settings.db_path) as conn:
        calls = [repo.volume_cost(conn, v).calls for v in (v1, v2)]
    first, second = sorted(settings.out_dir.glob("*.epub"))
    assert left() == []

    first.unlink()
    assert left() == [v1]
    assert pipeline.run_auto_queue(settings, sid).translated == [v1]
    assert first.is_file() and left() == []

    services.export(settings, v2, first)  # the reader names the file: it is written over
    assert left() == [v1]
    first.unlink()
    assert left() == [v1, v2]
    assert pipeline.run_auto_queue(settings, sid).translated == [v1, v2]
    assert first.is_file() and second.is_file() and left() == []

    # The log of a library that was moved still names the old folder.
    moved = settings.model_copy(update={"data_dir": tmp_path / "moved"})
    # Copied: Windows moves no folder with a database that this process may still have open.
    shutil.copytree(settings.data_dir, moved.data_dir, ignore=shutil.ignore_patterns("*-shm"))
    for book in (first, second):
        book.unlink()
    assert left(moved) == []
    with open_db(moved.db_path) as conn:
        repo.add_event(conn, volume_id=v1, kind="export", payload={"output": "a\0b"})
        conn.commit()
    assert left(moved) == [v1]
    with open_db(moved.db_path) as conn:
        assert [repo.volume_cost(conn, v).calls for v in (v1, v2)] == calls  # nothing was paid


def test_a_volume_finished_while_the_queue_runs_is_left_alone(tmp_path: Path) -> None:
    settings, (v1, v2) = _series(tmp_path)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, v1).series_id
    pipeline.run_auto_queue(settings, sid)
    for book in settings.out_dir.iterdir():
        book.unlink()
    begun: list[int] = []

    def on_step(vid: int, _step: services.QueueStep) -> None:
        begun.append(vid)
        services.export(settings, v2)  # by hand, from its page

    assert pipeline.run_auto_queue(settings, sid, on_step=on_step).translated == [v1]
    assert begun == [v1]  # the second one would have gone through the paid steps again


def test_a_book_written_outside_the_library_counts_while_it_is_there(tmp_path: Path) -> None:
    settings, (v1,) = _series(tmp_path, volumes=1)
    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, v1).series_id
    pipeline.run_auto_queue(settings, sid)
    out = tmp_path / "usb" / "mine.epub"
    services.export(settings, v1, out)
    assert services.queue_volumes(settings, sid, mode="auto") == []
    assert not services.last_export(settings, v1)[0].downloadable  # never served over HTTP
    # The drive is unplugged: the older file of that name in the library is not that book.
    out = Path(services.export(settings, v1, tmp_path / "usb").output)
    [older] = settings.out_dir.glob("*.epub")
    assert out.name == older.name
    out.unlink()
    assert [v.id for v in services.queue_volumes(settings, sid, mode="auto")] == [v1]
    assert not services.last_export(settings, v1)[0].downloadable


def test_auto_queue_stops_at_a_volume_with_failed_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, (v1, _v2) = _series(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, v1).series_id
    calls: list[int] = []

    def auto(_s: Settings, vid: int, **_k: object) -> pipeline.AutoResult:
        calls.append(vid)
        return pipeline.AutoResult(
            steps_done=["prescan", "translate"], written=2, failed=9, stopped_on_errors=True
        )

    monkeypatch.setattr(pipeline, "run_auto", auto)
    result = pipeline.run_auto_queue(settings, sid)
    assert result.failed == v1 and result.segments_failed == 9 and calls == [v1]


def test_auto_queue_goes_on_past_a_few_failed_lines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, (v1, v2) = _series(tmp_path)
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, v1).series_id

    def auto(_s: Settings, _vid: int, **_k: object) -> pipeline.AutoResult:
        return pipeline.AutoResult(steps_done=list(pipeline.AUTO_STEPS), written=2, failed=1)

    monkeypatch.setattr(pipeline, "run_auto", auto)
    result = pipeline.run_auto_queue(settings, sid)
    assert (result.translated, result.failed, result.missing) == ([v1, v2], None, 2)


def test_auto_queue_caps_each_volume_with_the_series_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, (v1, v2) = _series(tmp_path)
    settings = settings.model_copy(update={"budget_usd": 2.0})
    conn = connect(settings.db_path)
    sid = repo.get_volume(conn, v1).series_id
    repo.record_llm_call(
        conn, volume_id=v1, purpose="translate.scene", provider="p", model="m", cost_usd=0.25
    )
    caps: list[tuple[int, float | None]] = []

    def auto(s: Settings, vid: int, **_k: object) -> pipeline.AutoResult:
        caps.append((vid, s.budget_usd))
        repo.record_llm_call(
            connect(s.db_path),
            volume_id=vid,
            purpose="translate.scene",
            provider="p",
            model="m",
            cost_usd=0.5,
        )
        return pipeline.AutoResult(steps_done=list(planning.STEPS), written=1, failed=0)

    monkeypatch.setattr(pipeline, "run_auto", auto)
    result = pipeline.run_auto_queue(settings, sid, series_budget_usd=1.0)
    assert [vid for vid, _cap in caps] == [v1, v2]
    assert caps[0][1] == pytest.approx(1.0) and caps[1][1] == pytest.approx(0.25)
    assert result.translated == [v1, v2] and result.failed is None
