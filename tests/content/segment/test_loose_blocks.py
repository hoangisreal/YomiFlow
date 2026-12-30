"""Text outside paragraphs (<address>, <pre>, <figure>), pages listed twice, long pages."""

from __future__ import annotations

import functools
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.markup import XHTML, text_of
from yomiflow.content.segment.structure import PIPELINE_VERSION, coverage_gaps, segment_book
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.usecases.library import importing
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub

_LETTER = (
    "<h1>T</h1><p>Before.</p>"
    "<address>Mill Lane 4<br/>Old Town</address>"
    "<pre>Dear Rin,\n    come <b>home</b>.\n\n* * *\nTomo</pre>"
    '<figure><img src="x.png" alt=""/>The old mill<figcaption>Drawn by Rin.</figcaption></figure>'
    "<pre><code>print(1)</code></pre>"
    "<p>After.</p>"
)


def _open(path: Path) -> EpubBook:
    book = EpubBook.open(path)
    clean_book(book)
    return book


def _translated(tmp_path: Path, src: Path) -> tuple[sqlite3.Connection, int]:
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    for row in repo.list_segments(conn, volume_id=vol):
        repo.write_machine_translation(
            conn,
            segment_id=row.id,
            text="VI " + row.source_text,
            origin="llm",
            model="m",
            cache_key=None,
        )
    return conn, vol


def test_text_outside_paragraphs_is_segmented(tmp_path: Path) -> None:
    book = _open(build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", _LETTER)]))
    chapters = segment_book(book)
    texts = [s.skeleton.plain for ch in chapters for s in ch.segments]
    assert texts == [
        "T",
        "Before.",
        "Mill Lane 4Old Town",
        "Dear Rin,",
        "come home.",
        "Tomo",
        "The old mill",
        "Drawn by Rin.",
        "After.",
    ]
    assert coverage_gaps(book, chapters) == []  # code is not prose: nothing to report


@pytest.mark.parametrize("bilingual", [False, True])
def test_a_letter_in_pre_keeps_its_lines_and_indents(tmp_path: Path, bilingual: bool) -> None:
    src = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", _LETTER)])
    conn, vol = _translated(tmp_path, src)
    out = tmp_path / "vi.epub"
    report = export_volume(conn, vol, out, run_epubcheck=False, bilingual=bilingual)
    assert (report.mismatched, report.untranslated, report.failed) == (0, 0, [])
    assert report.validation_warnings == []
    root = EpubBook.open(out).document("OEBPS/Text/c.xhtml").getroot()
    pres = [text_of(p) for p in root.iter(f"{XHTML}pre")]
    assert pres == ["VI Dear Rin,\n    VI come home.\n\n* * *\nVI Tomo", "print(1)"]


def test_a_volume_from_before_these_blocks_still_exports_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The new lines move the number of every line below them: matched by the new rules only, the
    # rest of the chapter would go back to English.
    src = build_epub(tmp_path / "old.epub", [Chapter("c.xhtml", "C", _LETTER)])
    with monkeypatch.context() as m:
        m.setattr(importing, "segment_book", functools.partial(segment_book, loose_blocks=False))
        m.setattr(importing, "PIPELINE_VERSION", 10)
        conn, vol = _translated(tmp_path, src)
    assert len(repo.list_segments(conn, volume_id=vol)) == 4
    for _ in range(2):  # and again: the volume keeps its version
        report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
        assert (report.applied, report.untranslated, report.mismatched) == (4, 0, 0)
        assert not report.pipeline_stale
        assert repo.get_volume(conn, vol).pipeline_version == 10
    plain = build_epub(tmp_path / "plain.epub", [Chapter("c.xhtml", "C", "<p>One.</p>")])
    (tmp_path / "2").mkdir()
    conn2, vol2 = _translated(tmp_path / "2", plain)
    conn2.execute("UPDATE volume SET pipeline_version = 10")
    export_volume(conn2, vol2, tmp_path / "p.epub", run_epubcheck=False)
    assert repo.get_volume(conn2, vol2).pipeline_version == PIPELINE_VERSION


def _edit_opf(path: Path, old: str, new: str) -> None:
    with zipfile.ZipFile(path) as zf:
        entries = [(i, zf.read(i)) for i in zf.infolist()]
    with zipfile.ZipFile(path, "w") as zf:
        for info, data in entries:
            if info.filename.endswith(".opf"):
                assert old in data.decode()
                data = data.decode().replace(old, new, 1).encode()
            zf.writestr(info, data)


def test_a_page_the_spine_lists_twice_is_read_once(tmp_path: Path) -> None:
    src = build_epub(
        tmp_path / "b.epub",
        [Chapter("c1.xhtml", "One", "<p>One.</p>"), Chapter("c2.xhtml", "Two", "<p>Two.</p>")],
    )
    book = EpubBook.open(src)
    first = book.spine[-2].idref
    _edit_opf(src, "</spine>", f'<itemref idref="{first}"/></spine>')
    conn, vol = _translated(tmp_path, src)
    assert [s.plain_text for s in repo.list_segments(conn, volume_id=vol)] == ["One.", "Two."]
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert (report.applied, report.mismatched, report.validation_warnings) == (2, 0, [])


def test_import_errors_name_the_users_file(tmp_path: Path) -> None:
    src = build_epub(tmp_path / "My Book.epub", [Chapter("c.xhtml", "C", "<p>One.</p>")])
    with zipfile.ZipFile(src, "a") as zf:
        zf.writestr(
            "META-INF/encryption.xml",
            '<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container" '
            'xmlns:e="http://www.w3.org/2001/04/xmlenc#"><e:EncryptedData>'
            '<e:EncryptionMethod Algorithm="http://www.w3.org/2001/04/xmlenc#aes128-cbc"/>'
            '<e:CipherData><e:CipherReference URI="OEBPS/Text/c.xhtml"/></e:CipherData>'
            "</e:EncryptedData></encryption>",
        )
    conn = connect(tmp_path / "s.db")
    with pytest.raises(EpubError, match=r"^My Book\.epub: "):
        import_epub(conn, src, books_dir=tmp_path / "books", series="S")


def test_import_work_grows_with_the_page_not_with_its_square(tmp_path: Path) -> None:
    def steps(lines: int) -> int:
        """Python lines run and jumps taken. Seconds would depend on what else the machine does.
        Not seen: a walk that stays inside lxml, such as ``list(el.itersiblings())``."""
        rows = "".join(f"<p>Line <span>number</span> {i}.</p>" for i in range(lines))
        loose = "".join(f"Row <span>number</span> {i}.<br/>" for i in range(lines))
        body = f"{rows}<div>{loose}</div>"
        src = build_epub(tmp_path / f"{lines}.epub", [Chapter("c.xhtml", "C", body)])
        count = 0

        def step(*_event: object) -> None:
            nonlocal count
            count += 1

        watch, tool = sys.monitoring, sys.monitoring.OPTIMIZER_ID
        watch.use_tool_id(tool, "steps")
        try:
            for event in (watch.events.LINE, watch.events.JUMP):
                watch.register_callback(tool, event, step)
            watch.set_events(tool, watch.events.LINE | watch.events.JUMP)
            segment_book(_open(src))
        finally:
            watch.set_events(tool, 0)
            watch.free_tool_id(tool)
        return count

    assert steps(1600) < 8.5 * steps(200)
