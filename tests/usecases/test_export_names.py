"""Two volumes never export into one file, and a file YomiFlow did not write stays."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.epub.book import EpubBook
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.opds import scan_books
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings

ALIKE = ("A:B", "A?B", "A_B", "a|b")  # one file name, before


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    made = Settings(data_dir=tmp_path / "d").all_on("echo")
    made.ensure_dirs()
    return made


def _book(settings: Settings, tmp_path: Path, series: str, volume: int = 1) -> int:
    n = len(services.library(settings))
    body = f"<p>This is book number {n} of the shelf.</p>"
    epub = build_epub(tmp_path / f"in{n}.epub", [Chapter("c.xhtml", "C", body)], title=f"Book {n}")
    return services.import_book(settings, epub, series=series, volume=volume).volume_id


def _export(settings: Settings, vid: int, *, bilingual: bool = False) -> Path:
    """The file, after checking that it is what the page announced and offers now."""
    before = services.last_export(settings, vid)[0]
    out = Path(services.export(settings, vid, bilingual=bilingual).output)
    announced = before.file_name_bilingual if bilingual else before.file_name
    assert os.path.normcase(out.name) == os.path.normcase(announced)  # on Windows, in any case
    view, path = services.last_export(settings, vid)
    assert view.downloadable and path == out.resolve()
    return out


def test_titles_that_look_alike_in_a_file_name_stay_apart(
    settings: Settings, tmp_path: Path
) -> None:
    vols = {name: _book(settings, tmp_path, name) for name in ALIKE}
    made = {name: _export(settings, vid) for name, vid in vols.items()}
    assert len({p.name.casefold() for p in made.values()}) == len(ALIKE)
    assert made["A:B"].name == "A_B - T01 (vi).epub"  # the first keeps the plain name
    for name, path in made.items():
        assert EpubBook.open(path).series() == (name, 1)
        assert services.last_export(settings, vols[name])[0].downloadable
    # Again, in another order: each volume writes over its own file only.
    again = {name: _export(settings, vid) for name, vid in reversed(vols.items())}
    assert again == made and len(list(settings.out_dir.glob("*.epub"))) == len(ALIKE)
    both = {_export(settings, vid, bilingual=True).name.casefold() for vid in vols.values()}
    assert len(both) == len(ALIKE) and all("(song ngữ)" in name for name in both)
    assert len(list(settings.out_dir.glob("*.epub"))) == 2 * len(ALIKE)


def test_the_volumes_of_one_series_share_its_mark(settings: Settings, tmp_path: Path) -> None:
    # The home-network catalog groups books by the series in the file name.
    _book(settings, tmp_path, "A:B", 7)
    second = [_book(settings, tmp_path, "A?B", n) for n in (1, 2)]
    names = [_export(settings, vid).name for vid in second]
    assert names[0].replace("T01", "T02") == names[1] and not names[0].startswith("A_B - ")
    assert len({b.series for b in scan_books(settings.out_dir)}) == 1


def test_a_file_yomiflow_did_not_write_is_not_replaced(settings: Settings, tmp_path: Path) -> None:
    mine = settings.out_dir / "S - T01 (vi).epub"
    mine.parent.mkdir(parents=True, exist_ok=True)
    mine.write_bytes(b"put here by hand")
    vid = _book(settings, tmp_path, "S")
    first = _export(settings, vid)
    assert first.name == "S - T01 (vi) (2).epub" and _export(settings, vid) == first
    assert mine.read_bytes() == b"put here by hand"
    # Still a known volume of its series for the home-network catalog.
    assert [(b.series, b.ordinal) for b in scan_books(settings.out_dir)] == [("S", 1)] * 2


def test_a_series_renamed_into_a_taken_name_leaves_the_file_there(
    settings: Settings, tmp_path: Path
) -> None:
    older, newer = _book(settings, tmp_path, "Other"), _book(settings, tmp_path, "A?B")
    kept = _export(settings, newer)
    old_bytes = kept.read_bytes()
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE series SET name = 'A:B' WHERE name = 'Other'")
        conn.commit()
    assert _export(settings, older) != kept and kept.read_bytes() == old_bytes
    assert _export(settings, newer) == kept  # and its owner goes on using it


def test_the_file_of_a_removed_book_can_be_written_again(
    settings: Settings, tmp_path: Path
) -> None:
    gone = _book(settings, tmp_path, "S")
    path = _export(settings, gone)
    services.remove_volume(settings, gone)
    assert _export(settings, _book(settings, tmp_path, "S")) == path


@pytest.mark.parametrize("old_log", [False, True])
def test_a_moved_library_still_knows_its_own_files(
    settings: Settings, tmp_path: Path, old_log: bool
) -> None:
    vid = _book(settings, tmp_path, "S")
    name = _export(settings, vid).name
    if old_log:
        _logged_by_0_4(settings)
    moved = settings.model_copy(update={"data_dir": tmp_path / "moved"})
    settings.data_dir.rename(moved.data_dir)
    assert _export(moved, vid).name == name


def test_a_file_elsewhere_with_the_name_of_an_export_is_not_ours(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _book(settings, tmp_path, "S")
    name = _export(settings, vid).name
    usb = tmp_path / "usb"
    usb.mkdir()
    (usb / name).write_bytes(b"corrected by hand")
    first = services.export(settings, vid, usb).output
    assert Path(first).name == "S - T01 (vi) (2).epub"
    assert services.export(settings, vid, usb).output == first
    assert (usb / name).read_bytes() == b"corrected by hand"


def _logged_by_0_4(settings: Settings) -> None:
    """The log of 0.4.0 did not say whether an export went to the library's own folder."""
    with open_db(settings.db_path) as conn:
        conn.execute(
            "UPDATE event SET payload = json_remove(payload, '$.elsewhere') WHERE kind = 'export'"
        )
        conn.commit()


@pytest.mark.parametrize("old_log", [False, True])
def test_an_export_into_another_folder_called_out_owns_nothing_here(
    settings: Settings, tmp_path: Path, old_log: bool
) -> None:
    # A moved library knows its files by "out/<name>", which this other folder ends with as well.
    vid = _book(settings, tmp_path, "S")
    usb = tmp_path / "usb" / settings.out_dir.name
    there = Path(services.export(settings, vid, usb).output)
    mine = settings.out_dir / there.name
    mine.write_bytes(b"put here by hand")
    there.unlink()  # the drive is gone
    if old_log:
        _logged_by_0_4(settings)
    assert not services.last_export(settings, vid)[0].downloadable
    assert _export(settings, vid).name == "S - T01 (vi) (2).epub"
    assert mine.read_bytes() == b"put here by hand"


def test_names_that_differ_only_in_case_are_one_file(settings: Settings, tmp_path: Path) -> None:
    older, newer = _book(settings, tmp_path, "Other"), _book(settings, tmp_path, "ABC")
    kept = _export(settings, newer)
    before = kept.read_bytes()
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE series SET name = 'Abc' WHERE name = 'ABC'")
        conn.execute("UPDATE series SET name = 'ABC' WHERE name = 'Other'")
        conn.commit()
    assert _export(settings, older) != kept
    assert kept.read_bytes() == before


@pytest.mark.parametrize("way", ["relative", "symlink"])
def test_a_folder_reached_another_way_keeps_the_owners_of_its_files(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    older, newer = _book(settings, tmp_path, "Other"), _book(settings, tmp_path, "A?B")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "usb").mkdir()
    out = Path("usb")
    if way == "symlink":
        out = tmp_path / "link"
        try:
            out.symlink_to(tmp_path / "usb", target_is_directory=True)
        except OSError:
            pytest.skip("no symlinks on this system")
    kept = Path(services.export(settings, newer, out).output)
    before = kept.read_bytes()
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE series SET name = 'A:B' WHERE name = 'Other'")
        conn.commit()
    _export(settings, older)  # the log's newest file of that name is this one, elsewhere
    assert services.export(settings, older, out).output != str(kept)
    assert kept.read_bytes() == before


def test_an_export_elsewhere_does_not_take_over_a_moved_library(
    settings: Settings, tmp_path: Path
) -> None:
    older, newer = _book(settings, tmp_path, "Other"), _book(settings, tmp_path, "A?B")
    name = _export(settings, newer).name
    moved = settings.model_copy(update={"data_dir": tmp_path / "moved"})
    settings.data_dir.rename(moved.data_dir)
    before = (moved.out_dir / name).read_bytes()
    with open_db(moved.db_path) as conn:
        conn.execute("UPDATE series SET name = 'A:B' WHERE name = 'Other'")
        conn.commit()
    services.export(moved, older, tmp_path / "usb")
    assert _export(moved, older).name != name
    assert (moved.out_dir / name).read_bytes() == before


def test_removing_a_look_alike_does_not_rename_the_other_series(
    settings: Settings, tmp_path: Path
) -> None:
    first = _book(settings, tmp_path, "A:B")
    second = [_book(settings, tmp_path, "A?B", n) for n in (1, 2)]
    names = [_export(settings, vid).name for vid in (first, *second)]
    services.remove_volume(settings, first)
    assert [_export(settings, vid).name for vid in second] == names[1:]
    services.restore_volume(settings, first)
    assert _export(settings, first).name == names[0]


def test_a_book_removed_before_any_export_leaves_no_mark(
    settings: Settings, tmp_path: Path
) -> None:
    services.remove_volume(settings, _book(settings, tmp_path, "A:B"))
    assert _export(settings, _book(settings, tmp_path, "A?B")).name == "A_B - T01 (vi).epub"


def test_a_series_renamed_only_in_case_goes_on_with_its_file(
    settings: Settings, tmp_path: Path
) -> None:
    vid = _book(settings, tmp_path, "Abc")
    old = _export(settings, vid)
    with open_db(settings.db_path) as conn:
        conn.execute("UPDATE series SET name = 'ABC'")
        conn.commit()
    renamed = old.with_name("ABC - T01 (vi).epub")
    if not renamed.exists():  # Windows and macOS find the old file under the new name already
        os.link(old, renamed)
    # No mark for a second book; the case is the disk's (Windows keeps the one it has).
    assert _export(settings, vid).name.casefold() == "abc - t01 (vi).epub"


def test_the_log_names_the_file_as_it_is_after_writing(settings: Settings, tmp_path: Path) -> None:
    vid = _book(settings, tmp_path, "Abc")
    book, elsewhere = _export(settings, vid), tmp_path / "old.epub"
    try:
        book.rename(elsewhere)
        book.symlink_to(elsewhere)
    except OSError:
        pytest.skip("no symlinks on this system")
    assert _export(settings, vid) == book  # the link was replaced, and the page offers the book


def test_a_folder_given_to_the_command_line_is_no_exception(
    settings: Settings, tmp_path: Path
) -> None:
    vols = [_book(settings, tmp_path, name) for name in ALIKE[:2]]
    out = tmp_path / "usb"
    for _ in range(2):
        for vid in vols:
            data = ["--data-dir", str(settings.data_dir)]
            assert cli.main([*data, "export", str(vid), "-o", str(out)]) == 0
    assert len(list(out.iterdir())) == 2
    # A file named by the reader is written over, as cp does.
    named = tmp_path / "mine.epub"
    named.write_bytes(b"old")
    assert services.export(settings, vols[0], named).output == str(named)
    assert named.read_bytes() != b"old"
