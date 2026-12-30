"""A failed export leaves the last good book as it was, and an export says what it really holds."""

from __future__ import annotations

import io
import os
import re
import struct
import threading
import uuid
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from fontTools.ttLib import TTFont
from lxml import etree
from support.epub_builder import (
    SCENE_BREAK_BODY,
    Chapter,
    Resource,
    build_epub,
    build_font,
)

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


def _edited(src: Path, edit: Callable[[str, bytes], bytes], twice: str = "") -> Path:
    out = src.with_name("edited.epub")
    with zipfile.ZipFile(src) as old, zipfile.ZipFile(out, "w") as new:
        for info in old.infolist():
            new.writestr(info, edit(info.filename, old.read(info)), info.compress_type)
        if twice:
            new.writestr(twice, old.read(twice))
    return out


def _translated(settings: Settings, epub: Path) -> int:
    settings.ensure_dirs()
    vid = services.import_book(settings, epub, series="S", volume=1).volume_id
    with open_db(settings.db_path) as conn:
        for seg in repo.list_segments(conn, volume_id=vid):
            text = re.sub(r"[^<>]+(?=<|$)", "Chữ Việt", seg.source_text)
            repo.write_machine_translation(
                conn, segment_id=seg.id, text=text, origin="llm", model="m", cache_key=None
            )
    return vid


def _damaged_woff() -> bytes:
    font = TTFont(io.BytesIO(build_font("".join(map(chr, range(0x41, 0x241, 2))))))
    font.flavor = "woff"
    out = io.BytesIO()
    font.save(out)
    data = bytearray(out.getvalue())
    for at in range(44, 44 + 20 * len(font.keys()), 20):  # the table directory
        tag, offset, packed, size = struct.unpack(">4sLLL", data[at : at + 16])
        if tag == b"cmap":
            assert packed < size  # compressed, so damage is found while unpacking
            data[offset : offset + packed] = b"x" * packed
    return bytes(data)


EMPTY_NCX = Resource("toc.ncx", "application/x-dtbncx+xml", b"", "ncx")
EMPTY_PAGE = Resource("Text/x.xhtml", "application/xhtml+xml", b"", "x")
FONT = Resource("Fonts/f.ttf", "font/ttf", build_font("abc"), "f1")


@pytest.mark.parametrize(
    "flaw",
    ["empty ncx", "empty page", "no title", "no metadata", "font stored twice", "damaged font"],
)
@pytest.mark.filterwarnings("ignore:Duplicate name")
def test_a_book_that_could_be_imported_can_be_exported(tmp_path: Path, flaw: str) -> None:
    """Each of these was imported and translated without a word, and then never exported."""
    css = "@font-face{font-family:F;src:url(../Fonts/f.ttf)} p{font-family:F}"
    resources = {"empty ncx": [EMPTY_NCX], "empty page": [EMPTY_PAGE]}.get(flaw, [FONT])
    if flaw == "damaged font":
        resources = [Resource("Fonts/f.ttf", "font/ttf", _damaged_woff(), "f1")]
    ja = flaw == "empty page"  # only a Japanese book is turned horizontal, page by page
    body = "<h1>第一章</h1><p>「こんにちは」と彼は言った。静かな朝だった。</p>"
    chapter = Chapter("c.xhtml", "C", body if ja else SCENE_BREAK_BODY, lang="ja" if ja else "en")
    lang = "ja" if ja else "en"
    epub = build_epub(tmp_path / "in.epub", [chapter], css=css, resources=resources, language=lang)
    if flaw == "no title":
        epub = _edited(epub, lambda _n, data: re.sub(rb"<dc:title>.*?</dc:title>", b"", data))
    if flaw == "no metadata":
        epub = _edited(epub, lambda _n, d: re.sub(rb"<metadata.*?</metadata>", b"", d, flags=re.S))
    if flaw == "font stored twice":
        epub = _edited(epub, lambda _n, data: data, twice="OEBPS/Fonts/f.ttf")
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    vid = _translated(settings, epub)
    for bilingual in (False, True):
        services.export(settings, vid, bilingual=bilingual)
    books = [EpubBook.open(p) for p in settings.out_dir.glob("*.epub")]
    assert len(books) == 2
    for book in books:
        assert any(b"Vi\xe1\xbb\x87t" in book.read_bytes(i.path) for i in book.spine_documents())
    if flaw in (
        "no title",
        "no metadata",
    ):  # named by the volume, not by the library's own file name
        with open_db(settings.db_path) as conn:
            title = repo.get_volume(conn, vid).title
        assert {b.title for b in books} == {title, f"{title} (song ngữ)"}
        assert all(b.metadata("language") == ["vi"] for b in books)


@pytest.mark.parametrize("first", [b"<dc:identifier", b"<dc:title"])  # all, or a mix
def test_a_title_in_an_old_dc_metadata_block_is_the_title(tmp_path: Path, first: bytes) -> None:
    epub = _edited(
        build_epub(tmp_path / "in.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)], title="Old"),
        lambda _n, data: data.replace(first, b"<dc-metadata>" + first).replace(
            b"</dc:language>", b"</dc:language></dc-metadata>"
        ),
    )
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    vid = _translated(settings, epub)
    services.export(settings, vid, bilingual=True)
    [out] = settings.out_dir.glob("*.epub")
    book = EpubBook.open(out)
    assert book.metadata("title") == ["Old (song ngữ)"] and book.metadata("language") == ["vi"]
    [name] = book.metadata("identifier")
    if first == b"<dc:identifier":  # named as 0.6.2 did, which did not see an identifier in there
        with open_db(settings.db_path) as conn:
            seed = repo.get_volume(conn, vid).source_sha256
        kept = uuid.uuid5(uuid.NAMESPACE_URL, f"yomiflow-vi-bilingual:{seed}")
        assert name == f"urn:uuid:{kept}"


@pytest.mark.parametrize(
    "mark", [b'epub:type="page-list"', b'role="doc-pagelist"', b'epub:type="landmarks"']
)
def test_page_numbers_are_not_renamed_to_chapters(tmp_path: Path, mark: bytes) -> None:
    chapter = Chapter("c.xhtml", "Chapter One", "<h1>Chapter One</h1><p>Hello there.</p>")
    pages = b'<nav %s><ol><li><a href="Text/c.xhtml">17</a></li></ol></nav></body>' % mark
    epub = _edited(
        build_epub(tmp_path / "in.epub", [chapter]),
        lambda name, data: data.replace(b"</body>", pages) if name.endswith("nav.xhtml") else data,
    )
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    services.export(settings, _translated(settings, epub))
    [out] = settings.out_dir.glob("*.epub")
    nav = EpubBook.open(out).read_bytes("OEBPS/nav.xhtml").decode()
    assert ">17</a>" in nav and "Chapter One</a>" not in nav  # the contents are translated
