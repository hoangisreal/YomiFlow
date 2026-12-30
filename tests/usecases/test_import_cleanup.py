"""A failed import leaves no copy of the book in the library's books/ folder (release audit)."""

import threading
import zipfile
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.content.segment.structure import Chapter as SegmentedChapter
from yomiflow.content.segment.structure import segment_book
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.infra.store.errors import AlreadyImportedError, VolumeTakenError
from yomiflow.usecases.library import importing
from yomiflow.usecases.library.importing import import_epub


def _books(tmp_path: Path) -> list[str]:
    books = tmp_path / "b"
    return sorted(p.name for p in books.iterdir()) if books.exists() else []


def test_a_book_without_text_leaves_no_copy(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    art = build_epub(
        tmp_path / "art.epub", [Chapter("c.xhtml", "", "<div><img src='x.png' alt=''/></div>")]
    )
    with pytest.raises(FormatError):
        import_epub(conn, art, books_dir=tmp_path / "b", series="S")
    assert _books(tmp_path) == []


def test_an_unreadable_book_leaves_no_copy(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    broken = tmp_path / "broken.epub"
    with zipfile.ZipFile(broken, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
    with pytest.raises(EpubError):
        import_epub(conn, broken, books_dir=tmp_path / "b", series="S")
    assert _books(tmp_path) == []


def test_a_refused_import_keeps_only_the_books_already_there(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    first = build_epub(tmp_path / "a.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    import_epub(conn, first, books_dir=tmp_path / "b", series="S", volume=1)
    kept = _books(tmp_path)
    other = build_epub(tmp_path / "o.epub", [Chapter("c.xhtml", "C", "<p>Other.</p>")])
    with pytest.raises(VolumeTakenError):
        import_epub(conn, other, books_dir=tmp_path / "b", series="S", volume=1)
    assert _books(tmp_path) == kept and len(kept) == 1


def test_a_failed_import_does_not_take_the_book_of_another_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two windows import one file: the first copied it, the second found the copy there, then
    the first was refused and removed it. The second volume could never be exported."""
    db, books = tmp_path / "s.db", tmp_path / "b"
    conn = connect(db)
    old = build_epub(tmp_path / "a.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    import_epub(conn, old, books_dir=books, series="S", volume=1)
    new = build_epub(tmp_path / "o.epub", [Chapter("c.xhtml", "C", "<p>Other.</p>")])
    segment = segment_book
    ready, refused = threading.Event(), threading.Event()
    second: list[Future[int]] = []
    first = threading.current_thread()

    def import_second() -> int:
        return import_epub(connect(db), new, books_dir=books, series="S", volume=2)

    with ThreadPoolExecutor(1) as other:

        def interleaved(*args: Any, **kwargs: Any) -> list[SegmentedChapter]:
            made = segment(*args, **kwargs)
            if threading.current_thread() is not first:  # the other window
                ready.set()
                assert refused.wait(10)
            else:
                second.append(other.submit(import_second))
                assert ready.wait(10)
            return made

        monkeypatch.setattr(importing, "segment_book", interleaved)
        with pytest.raises(VolumeTakenError):
            import_epub(conn, new, books_dir=books, series="S", volume=1)
        refused.set()
        vol = second[0].result()
    assert Path(repo.get_volume(conn, vol).source_path).read_bytes() == new.read_bytes()


def test_a_refused_import_leaves_the_book_it_restored_in_a_moved_library(tmp_path: Path) -> None:
    """The volume still names the folder of its import; its lost file came back, then went."""
    conn = connect(tmp_path / "s.db")
    book = build_epub(tmp_path / "a.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    vol = import_epub(conn, book, books_dir=tmp_path / "old", series="S")
    Path(repo.get_volume(conn, vol).source_path).unlink()
    with pytest.raises(AlreadyImportedError):
        import_epub(conn, book, books_dir=tmp_path / "b", series="S")
    found = importing.source_file(repo.get_volume(conn, vol).source_path, tmp_path / "b")
    assert found.read_bytes() == book.read_bytes()


def test_an_import_stopped_while_reading_leaves_the_copy_another_one_uses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, books = tmp_path / "s.db", tmp_path / "b"
    conn = connect(db)
    book = build_epub(tmp_path / "a.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])

    def stopped(*_a: object, **_k: object) -> None:
        monkeypatch.undo()
        import_epub(connect(db), book, books_dir=books, series="S")  # the other window
        raise KeyboardInterrupt

    monkeypatch.setattr(importing, "segment_book", stopped)
    with pytest.raises(KeyboardInterrupt):
        import_epub(conn, book, books_dir=books, series="S")
    [vol] = repo.list_volumes(conn)
    assert Path(vol.source_path).read_bytes() == book.read_bytes()
    assert _books(tmp_path) == [Path(vol.source_path).name]


def test_a_volume_never_comes_without_the_hand_edits_of_its_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = connect(tmp_path / "s.db")
    book = build_epub(tmp_path / "a.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])

    def killed(*_a: object, **_k: object) -> int:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(repo, "apply_overrides", killed)
        import_epub(conn, book, books_dir=tmp_path / "b", series="S")
    assert repo.list_volumes(conn) == [] and _books(tmp_path) == []
    assert repo.list_series(conn) == []  # nor an empty series on the shelf
