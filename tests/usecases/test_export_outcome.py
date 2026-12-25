"""A failed export leaves the last good book as it was, and an export says what it really holds."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from lxml import etree
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.validate import check_epub
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.jobs.kinds import job_fn
from yomiflow.shared.errors import code_of
from yomiflow.usecases import pipeline, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services import ResetAsk
from yomiflow.usecases.services.exports import export_current


@pytest.fixture
def library(tmp_path: Path) -> tuple[Settings, int]:
    """One volume, read ahead, translated and exported."""
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "in.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)], title="B")
    vid = services.import_book(settings, epub, series="S", volume=1).volume_id
    pipeline.run(settings, vid)
    services.export(settings, vid)
    return settings, vid


def _files(settings: Settings) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in settings.out_dir.iterdir()}


def _current(settings: Settings, vid: int) -> bool:
    with open_db(settings.db_path) as conn:
        return export_current(conn, settings, vid)


def test_a_damaged_book_does_not_take_the_place_of_the_last_good_one(
    library: tuple[Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = library
    good, view = _files(settings), services.last_export(settings, vid)
    broken = staticmethod(lambda tree: etree.tostring(tree)[:-9])  # the last tag is cut off
    with monkeypatch.context() as m:
        m.setattr(EpubBook, "_serialize", broken)
        with pytest.raises(StoreError, match="không được lưu") as failed:
            services.export(settings, vid)
        assert (code_of(failed.value) or ("",))[0] == "export_damaged"
        # The automatic run says so too, not that the book is done.
        with pytest.raises(StoreError) as auto:
            pipeline._export(settings, vid)
        assert (code_of(auto.value) or ("",))[0] == "export_damaged"
    assert _files(settings) == good and services.last_export(settings, vid) == view
    assert _current(settings, vid)


def test_a_file_that_cannot_be_replaced_stays_and_nothing_is_left_beside_it(
    library: tuple[Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = library
    good = _files(settings)

    def locked(*_args: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(os, "replace", locked)
    with pytest.raises(PermissionError):
        services.export(settings, vid)
    assert _files(settings) == good


@pytest.mark.parametrize("bilingual", [False, True])
@pytest.mark.parametrize(
    "fault",
    [
        '<p foo:type="x">One, two.</p>',  # a prefix nobody declared
        '<p id="a" id="a">One, two.</p>',
        '<p>One, two.</span></p><p foo:type="x">Three.</p>',  # hides the second one
    ],
)
def test_a_fault_the_source_book_already_has_does_not_stop_the_export(
    tmp_path: Path, fault: str, bilingual: bool
) -> None:
    # Reading apps have coped with it so far; the reader could never get the book otherwise.
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    body = f"<p>Hello there.</p>{fault}<p>Good night.</p>"
    chapters = [Chapter("a.xhtml", "A", body), Chapter("b.xhtml", "B", "<p>A sound chapter.</p>")]
    epub = build_epub(tmp_path / "in.epub", chapters)
    assert len(check_epub(epub).structure) == 1
    vid = services.import_book(settings, epub, series="S", volume=1).volume_id
    with open_db(settings.db_path) as conn:
        for line in repo.list_segments(conn, volume_id=vid):
            text = f"Câu tiếng Việt dài hơn hẳn câu gốc số {line.id}."
            repo.set_human_translation(conn, segment_id=line.id, text=text)
    report = services.export(settings, vid, bilingual=bilingual)
    assert report.applied and len(report.validation_warnings) == 1
    assert "a.xhtml" in report.validation_warnings[0]
    assert (report.source_faults, report.new_warnings) == (1, 0)  # nothing for the reader to do


def _hand_edit(settings: Settings, vid: int) -> None:
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0]
        repo.set_human_translation(conn, segment_id=line.id, text="Sửa trong lúc đang xuất.")


def _reset(settings: Settings, vid: int) -> None:
    services.reset(settings, ResetAsk(volume_ids=[vid]))


@pytest.mark.parametrize("change", [_hand_edit, _reset])
def test_a_change_made_while_the_book_is_written_is_not_taken_for_exported(
    library: tuple[Settings, int],
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[Settings, int], None],
) -> None:
    settings, vid = library
    assert _current(settings, vid)
    save = EpubBook.save

    def slow_save(book: EpubBook, *args: object, **kwargs: object) -> Path:
        change(settings, vid)  # the lines are read by now
        return save(book, *args, **kwargs)  # type: ignore[arg-type]

    with monkeypatch.context() as m:
        m.setattr(EpubBook, "save", slow_save)
        services.export(settings, vid)
    assert not _current(settings, vid)
    if change is _hand_edit:
        services.export(settings, vid)
        assert _current(settings, vid)
    else:  # of text that is gone: nothing to offer
        assert services.last_export(settings, vid)[0].report is None


def _spoil(settings: Settings, vid: int) -> None:
    """One stored line whose tags do not fit its paragraph, as an old version could leave."""
    with open_db(settings.db_path) as conn:
        line = repo.list_segments(conn, volume_id=vid)[0]
        repo.set_human_translation(conn, segment_id=line.id, text="Dòng này.")
        conn.execute(
            "UPDATE translation SET text = '<t9>Dòng này.</t9>' WHERE segment_id = ?", (line.id,)
        )
        conn.commit()


def test_the_automatic_run_says_what_its_book_still_lacks(
    library: tuple[Settings, int], capsys: pytest.CaptureFixture[str]
) -> None:
    settings, vid = library
    run = job_fn(settings, vid, "auto")
    assert run(lambda _f, _m: None, threading.Event()).code == "auto_exported_open"
    _spoil(settings, vid)
    out = run(lambda _f, _m: None, threading.Event())
    assert out.code == "auto_exported_check"
    assert (out.data["left"], out.data["warnings"]) == (1, 0) and out.data["file"]

    with open_db(settings.db_path) as conn:
        sid = repo.get_volume(conn, vid).series_id
    queue = pipeline.run_auto_queue(settings, sid)
    assert queue.translated == [] and services.queue_volumes(settings, sid, mode="auto") == []
    next(settings.out_dir.iterdir()).unlink()
    assert pipeline.run_auto_queue(settings, sid).to_check == [vid]

    assert cli.main(["--data-dir", str(settings.data_dir), "export", str(vid)]) == 0
    assert "1 đoạn có bản dịch không khớp thẻ định dạng" in capsys.readouterr().out
    with open_db(settings.db_path) as conn:
        conn.execute(
            "UPDATE segment SET source_hash = 'x' WHERE id = (SELECT MAX(id) FROM segment)"
        )
        conn.commit()
    assert cli.main(["--data-dir", str(settings.data_dir), "export", str(vid)]) == 0
    assert "1 đoạn không còn khớp với sách gốc" in capsys.readouterr().out


def test_the_automatic_run_passes_on_a_warning_about_the_file(
    library: tuple[Settings, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = library
    report = services.export(settings, vid).model_copy(update={"validation_warnings": ["w"]})
    monkeypatch.setattr(services, "export", lambda *_a, **_k: report)
    out = job_fn(settings, vid, "auto")(lambda _f, _m: None, threading.Event())
    assert (out.code, out.data["left"], out.data["warnings"]) == ("auto_exported_check", 0, 1)


@pytest.mark.parametrize(
    ("said", "ran", "shown"),
    [
        ("OK", True, ""),
        ("ERROR(RSC-005): c.xhtml(3,4): bad", True, "epubcheck báo lỗi hoặc cảnh báo"),
        ("epubcheck did not run: timed out", False, "epubcheck không chạy được"),
        ("epubcheck skipped: no usable launcher", False, "epubcheck không chạy được"),
    ],
)
def test_an_epubcheck_that_did_not_run_found_nothing(
    library: tuple[Settings, int],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    said: str,
    ran: bool,
    shown: str,
) -> None:
    settings, vid = library
    monkeypatch.setattr("yomiflow.usecases.library.export.epubcheck_report", lambda *_a, **_k: said)
    assert cli.main(["--data-dir", str(settings.data_dir), "export", str(vid)]) == 0
    text = capsys.readouterr().out
    assert shown in text and ("cảnh báo: epubcheck" in text) == bool(shown)
    report = services.last_export(settings, vid)[0].report
    assert report is not None and (report.epubcheck, report.epubcheck_ran) == (said, ran)
