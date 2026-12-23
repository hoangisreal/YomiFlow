"""A failed import leaves no copy of the book in the library's books/ folder (release audit)."""

import zipfile
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.store.db import connect
from yomiflow.infra.store.errors import VolumeTakenError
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
