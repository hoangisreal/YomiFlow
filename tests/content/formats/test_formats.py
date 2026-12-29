"""Format layer: content probing, TXT decoding/chapters → EPUB, Calibre as a process."""

import codecs
import os
import sys
import zipfile
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats import calibre, ensure_epub, probe
from yomiflow.content.formats.errors import (
    DrmError,
    EncodingError,
    FormatError,
    UnsupportedFormatError,
)
from yomiflow.content.formats.txt import decode, heading_number, split_chapters, write_epub
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.usecases.config import Settings

NOVEL = """My Little Novel

Prologue

It was a quiet night before everything began.

Chapter 1: The Start

“Hello,” said Rin.

Tomo nodded and walked away.

* * *

Morning came over the river.

Chapter 2

Rin read the last line again.

Chapter 1

The quoted heading above is out of order and stays text.

Afterword

Thanks for reading.
"""


def test_decode_respects_bom_strict_utf8_and_refuses_a_wrong_explicit_encoding() -> None:
    assert decode("Tiếng Việt".encode("utf-8-sig")).encoding == "utf-8-sig"
    assert decode("Tiếng Việt".encode("utf-16")).text == "Tiếng Việt"
    plain = decode("Chào\r\nbạn".encode())
    assert (plain.text, plain.encoding, plain.guessed) == ("Chào\nbạn", "utf-8", False)
    with pytest.raises(EncodingError):
        decode("Tiếng Việt".encode(), "ascii")
    for codec in ("utf-16", "utf-32"):  # cut short
        with pytest.raises(EncodingError):
            decode("Tiếng Việt".encode(codec)[:-1])


def test_decode_guesses_a_legacy_encoding_and_says_so() -> None:
    text = "Le café était très agréable, n'est-ce pas ? Où êtes-vous allés déjà ? " * 20
    got = decode(text.encode("cp1252"))
    assert got.guessed and got.text == text


def _cp1258(text: str) -> bytes:
    """Vietnamese as Windows-1258 stores it: base letter, then a combining tone byte."""
    import unicodedata

    tones = {chr(c) for c in (0x300, 0x301, 0x303, 0x309, 0x323)}
    out = b""
    for ch in text:
        try:
            out += ch.encode("cp1258")
        except UnicodeEncodeError:
            parts = unicodedata.normalize("NFD", ch)
            base = unicodedata.normalize("NFC", "".join(c for c in parts if c not in tones))
            out += (base + "".join(c for c in parts if c in tones)).encode("cp1258")
    return out


@pytest.mark.parametrize(
    "text",
    [
        # Test report 2026-12-15: read as cp1252/cp1250 ("ðoòc", "trõÌi"), exit 0, no warning.
        "Tên tôi là Lan. Tôi thích đọc sách và nghe nhạc.\n" * 3,
        "Hôm nay trời đẹp quá!\n",
        "Cà phê đá, chuyện kể về Hà Nội.\n",
        "Chương 1\n\nCà phê đá, chuyện kể về mùa hè năm ấy.\n",
        "Chapter 1\n\nCà phê đá, chuyện kể.\n\nShe ordered a cà phê đá and sat down.\n",
    ],
)
def test_decode_recognises_vietnamese_in_windows_1258(text: str) -> None:
    got = decode(_cp1258(text))
    # Composed (NFC): the combining tone bytes left "chuyện" as e + marks, unlike typed text.
    assert (got.encoding, got.text) == ("cp1258", text)
    assert decode(_cp1258(text), "cp1258").text == text


@pytest.mark.parametrize(
    ("text", "codec"),
    [
        # Review of the cp1258 check: ã→ă and õ→ơ made Portuguese "Vietnamese".
        ("Não sei se são informações corretas, mas ele não está aqui. " * 8, "cp1252"),
        ("Привет, мир! Это обычный русский текст для проверки кодировки. " * 8, "cp1251"),
        ("Perché non può venire? Così è la città, già più bella. " * 8, "cp1252"),
    ],
)
def test_western_and_cyrillic_text_is_never_taken_for_vietnamese(text: str, codec: str) -> None:
    got = decode(text.encode(codec))
    assert got.encoding != "cp1258" and got.text == text


def test_importing_a_guessed_encoding_says_which(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from yomiflow.usecases.library.importing import import_epub

    src = tmp_path / "vi.txt"
    src.write_bytes(_cp1258("Chương 1\n\nHôm nay trời đẹp quá!\n"))
    with open_db(tmp_path / "db.sqlite") as conn, caplog.at_level("WARNING"):
        import_epub(conn, src, books_dir=tmp_path / "books", series="S")
    assert "đoán bảng mã cp1258" in caplog.text


def test_reimport_refuses_an_encoding_it_cannot_use(tmp_path: Path) -> None:
    # Test report 2026-12-15: "reimport 1 --encoding cp1258" re-read the stored EPUB and
    # silently ignored the flag; only the TXT itself can be decoded again.
    from yomiflow.usecases.library.importing import import_epub
    from yomiflow.usecases.library.reimport import reimport_volume

    src = tmp_path / "book.txt"
    src.write_text(NOVEL, encoding="utf-8")
    books = tmp_path / "books"
    with open_db(tmp_path / "db.sqlite") as conn:
        vid = import_epub(conn, src, books_dir=books, series="S")
        with pytest.raises(ValueError, match="encoding"):
            reimport_volume(conn, vid, None, books_dir=books, encoding="cp1258")


@pytest.mark.parametrize(
    ("line", "num"),
    [
        ("Chapter 3: The Fall", 3),
        ("CHAPTER IV", 4),
        ("Chapter Twelve", 12),
        ("Chương 7 - Mưa", 7),
        ("第十二章 雨", 12),
        ("第３話", 3),
        ("Prologue", 0),
        ("プロローグ", 0),
        ("Rin said that chapter 3 of the textbook was boring.", None),
        ("Chapter 3 " + "x" * 90, None),
        ("Volume 2 Chapter 7: Rain", 7),
        ("Vol. 2 Ch. 7", 7),
        ("Quyển 2 - Chương 7", 7),
        ("第二巻 第七章 雨", 7),
        ("Volume 2 Epilogue", 0),
        ("Chapter Twenty-One", 21),
        ("Chapter Thirty Two: Dusk", 32),
        ("Chapter Twenty Nights", 20),
        ("Chapter 1.5", 1),
        ("## Chapter 4", 4),
        ("**Chapter 4**", 4),
        ("[Chapter 4: Rain]", 4),
        ("Ch. 12", 12),
        ("Chapter 3 was the hardest one to write, Rin thought.", None),
        ("Part 2 of the plan was simple.", None),
        ("Part of me wanted to leave.", None),
        ("Chapter and verse, he knew it all.", None),
        ("Vol au vent for dinner", None),
        ("[Book 3 acquired]", None),
        ("[Quest: Chapter 3 complete]", None),
        ("#3 on the list", None),
    ],
)
def test_heading_number(line: str, num: int | None) -> None:
    assert heading_number(line) == num


def test_split_chapters_by_combined_signals() -> None:
    chapters = split_chapters(NOVEL)
    assert [c.title for c in chapters] == [
        "Mở đầu",
        "Prologue",
        "Chapter 1: The Start",
        "Chapter 2",
        "Afterword",
    ]
    assert chapters[0].blocks == ["My Little Novel"]
    # Scene break kept as a marker between paragraphs.
    assert chapters[2].blocks == [
        "“Hello,” said Rin.",
        "Tomo nodded and walked away.",
        "",
        "Morning came over the river.",
    ]
    assert "Chapter 1" in chapters[3].blocks  # out-of-order number is prose


def test_split_chapters_unwraps_hard_wrapped_text() -> None:
    line = "word " * 13  # ~65 chars, like Project Gutenberg's wrap
    para = "\n".join([line.strip()] * 4 + ["end of paragraph."])
    text = "Chapter 1\n\n" + "\n\n".join([para] * 6)
    chapters = split_chapters(text)
    assert len(chapters) == 1 and len(chapters[0].blocks) == 6
    assert chapters[0].blocks[0].endswith("word end of paragraph.")


def test_split_chapters_one_paragraph_per_line_without_blank_lines() -> None:
    text = "Chapter 1\nRin smiled.\nTomo frowned.\nChapter 2\nNight fell.\n"
    chapters = split_chapters(text)
    assert [(c.title, c.blocks) for c in chapters] == [
        ("Chapter 1", ["Rin smiled.", "Tomo frowned."]),
        ("Chapter 2", ["Night fell."]),
    ]


def test_dense_dialogue_and_cjk_lines_are_never_glued() -> None:
    # One paragraph per line with blank lines between: short dialogue, not a wrapped file.
    lines = [f"“Line {i} of the talk,” Rin said, a little louder this time." for i in range(40)]
    chapters = split_chapters("Chapter 1\n\n" + "\n\n".join(lines))
    assert len(chapters[0].blocks) == 40
    # No blank lines at all, Japanese: every line its own paragraph, no ASCII spaces added.
    jp = [f"「これは{i}番目の台詞です。」" for i in range(30)]
    chapters = split_chapters("第一章\n" + "\n".join(jp))
    assert chapters[0].blocks == jp


def test_table_of_contents_does_not_swallow_the_book() -> None:
    toc = "Contents\n\nChapter 1\n\nChapter 2\n\nChapter 3\n\n"
    body = "".join(f"Chapter {n}\n\nText of chapter {n}.\n\nMore of {n}.\n\n" for n in (1, 2, 3))
    titles = [c.title for c in split_chapters(toc + body)]
    assert titles == ["Mở đầu", "Chapter 1", "Chapter 2", "Chapter 3"]


def test_a_wrapped_line_starting_like_a_heading_stays_prose() -> None:
    long = "the quick brown fox jumps over the lazy dog again and again ok"
    para = f"{long}\nextra care was taken to keep {long[:40]}\n{long}\nend."
    chapters = split_chapters("Chapter 1\n\n" + "\n\n".join([para] * 6))
    assert len(chapters[0].blocks) == 6


PROSE = [
    "“Wait.”",
    "Rin turned around slowly, and for a long moment she said nothing at all to him.",
    "“What?”",
    "The bus pulled away from the stop, leaving the two of them in the cold evening air.",
    "“Nothing,” she said. “Forget it.”",
]


@pytest.mark.parametrize("tail", ["", "\n"])
def test_paragraph_per_line_files_are_never_unwrapped(tail: str) -> None:
    body = "\n".join(PROSE * 8)
    # No blank line at all, and blank lines only around headings: both one paragraph per line.
    assert len(split_chapters("Chapter 1\n" + body + tail)[0].blocks) == 40
    three = "".join(f"Chapter {n}\n\n{body}\n\n" for n in (1, 2, 3))
    assert [len(c.blocks) for c in split_chapters(three + tail)] == [40, 40, 40]


def test_prose_starting_with_a_special_word_is_not_a_heading() -> None:
    text = "Chapter 1\nExtra helpings were served at dinner that night.\nRin ate.\n"
    assert [c.title for c in split_chapters(text)] == ["Chapter 1"]
    assert heading_number("Extra 2: The Beach") == 0


def test_a_toc_tail_and_parts_keep_every_chapter() -> None:
    toc = "Contents\n\nChapter 1\n\nChapter 2\n\nChapter 3\n\nTranslated by X\n\n"
    body = "".join(f"Chapter {n}\n\nText of chapter {n}.\n\n" for n in (1, 2, 3))
    assert [c.title for c in split_chapters(toc + body)][1:] == [
        "Chapter 1",
        "Chapter 2",
        "Chapter 3",
    ]
    parts = "".join(
        f"Part {p}\n\n"
        + "".join(f"Chapter {n}\n\nText of part {p}, chapter {n}.\n\n" for n in (1, 2))
        for p in (1, 2)
    )
    assert [c.title for c in split_chapters(parts)] == [
        "Part 1 — Chapter 1",
        "Chapter 2",
        "Part 2 — Chapter 1",
        "Chapter 2",
    ]


def _novel(*headings: str) -> str:
    return "".join(f"{h}\n\nText of {h}.\n\nMore of it.\n\n" for h in headings)


@pytest.mark.parametrize(
    ("headings", "titles"),
    [
        # Review V14: each of these came out as one or two huge chapters.
        ([f"Volume {v} Chapter {n}" for v in (1, 2) for n in (1, 2, 3)], None),
        ([f"Vol. {v} Ch. {n}" for v in (1, 2) for n in (1, 2)], None),
        (["Volume 1 Prologue", "Volume 1 Chapter 1", "Chapter 2", "Volume 2 Chapter 1"], None),
        ([f"第{v}巻 第{n}章" for v in "一二" for n in "一二三"], None),
        ([f"Chapter {n}" for n in ("1", "1.5", "2", "2.5", "3")], None),
        ([f"Chapter {n}" for n in ("5.8", "5.9", "5.10", "6")], None),
        ([f"Chapter {n}" for n in ("Nineteen", "Twenty", "Twenty-One", "Twenty-Two")], None),
        ([f"Chapter {n} (Part {k})" for n in (1, 2) for k in (1, 2)], None),
        ([f"# Chapter {n}: Rain" for n in (1, 2, 3)], [f"Chapter {n}: Rain" for n in (1, 2, 3)]),
        ([f"[Chapter {n}]" for n in (1, 2, 3)], [f"Chapter {n}" for n in (1, 2, 3)]),
        ([f"Ch. {n}" for n in (1, 2, 3)], None),
    ],
)
def test_common_numbering_styles_keep_every_chapter(
    headings: list[str], titles: list[str] | None
) -> None:
    want = titles or headings
    chapters = split_chapters(_novel(*headings))
    assert [c.title for c in chapters] == want
    assert all(len(c.blocks) == 2 for c in chapters)
    # One paragraph per line, no blank lines at all.
    dense = split_chapters(_novel(*headings).replace("\n\n", "\n"))
    assert [c.title for c in dense] == want
    # A table of contents at the start of the file does not claim the numbers.
    toc = "Contents\n\n" + "".join(f"{h}\n\n" for h in headings)
    assert [c.title for c in split_chapters(toc + _novel(*headings))] == ["Mở đầu", *want]


def test_parts_inside_chapters_stay_in_their_chapter() -> None:
    def chapter(n: int) -> str:
        return f"Chapter {n}\n\n" + _novel("Part 1", "Part 2", "Part 3")

    chapters = split_chapters("".join(chapter(n) for n in (1, 2, 3)))
    assert [c.title for c in chapters] == ["Chapter 1", "Chapter 2", "Chapter 3"]
    assert chapters[1].blocks[0] == "Part 1" and len(chapters[1].blocks) == 9
    toc = "".join(f"Chapter {n}\n\nPart 1\n\nPart 2\n\nPart 3\n\n" for n in (1, 2, 3))
    again = split_chapters("Contents\n\n" + toc + "".join(chapter(n) for n in (1, 2, 3)))
    assert [c.title for c in again] == ["Mở đầu", "Chapter 1", "Chapter 2", "Chapter 3"]


def test_one_chapter_line_does_not_swallow_a_book_made_of_parts() -> None:
    parts = [f"Part {n}" for n in range(1, 9)]
    titles = [c.title for c in split_chapters("Chapter 1\n\n" + _novel(*parts))]
    assert titles[-8:] == parts


def test_a_volume_with_an_introduction_restarts_the_chapters() -> None:
    text = _novel("Volume 1", "Chapter 1", "Chapter 2", "Volume 2", "Chapter 1", "Chapter 2")
    assert [c.title for c in split_chapters(text)][-3:] == ["Volume 2", "Chapter 1", "Chapter 2"]


def test_a_heading_right_above_its_text_is_found() -> None:
    text = "".join(f"Chapter {n}: Rain\nRin ran home.\n\nIt got dark.\n\n" for n in (1, 2, 3))
    chapters = split_chapters(text)
    assert [(c.title, len(c.blocks)) for c in chapters] == [
        (f"Chapter {n}: Rain", 2) for n in (1, 2, 3)
    ]


def test_sentences_that_open_like_a_heading_split_nothing() -> None:
    prose = [
        "Chapter 2 was the one she liked best.",
        "Part of me wanted to run.",
        "Part 3 of the plan was to wait, he said.",
        "Volume 4 of the encyclopedia fell on his foot!",
        "[Part 2 of the quest is complete]",
        "Chapter 2: she read the words again, slowly.",
    ]
    text = "Chapter 1\n\n" + "\n\n".join(["Rin ran home.", *prose]) + "\n\n" + _novel("Chapter 2")
    chapters = split_chapters(text)
    assert [c.title for c in chapters] == ["Chapter 1", "Chapter 2"]
    assert chapters[0].blocks == ["Rin ran home.", *prose]


@pytest.mark.parametrize(
    "headings",
    [
        [f"Chương {n}: kẻ thù đã xuất hiện..." for n in range(1, 6)],
        [f"Chapter {n} who is she?" for n in range(1, 6)],
        [f"Phần {n}: kẻ thù đã xuất hiện." for n in range(1, 6)],
        ["Chapter 1: Rain", "Chapter 2: the road goes on forever...", "Chapter 3: Dusk"],
    ],
)
def test_titles_that_read_like_a_sentence_are_still_chapters(headings: list[str]) -> None:
    assert [c.title for c in split_chapters(_novel(*headings))] == headings
    assert heading_number(headings[1], is_title=True) == 2  # what the aligner asks


def test_a_sentence_about_a_chapter_far_away_splits_nothing() -> None:
    text = _novel("Chapter 1", "Chapter 2") + "Chapter 9 was the one she liked best.\n\nThe end.\n"
    assert [c.title for c in split_chapters(text)] == ["Chapter 1", "Chapter 2"]


def test_reimport_keeps_the_txt_duplicate_guard(tmp_path: Path) -> None:
    from yomiflow.usecases.library.importing import import_epub
    from yomiflow.usecases.library.reimport import reimport_volume

    src = tmp_path / "book.txt"
    src.write_text(NOVEL, encoding="utf-8")
    books = tmp_path / "books"
    with open_db(tmp_path / "db.sqlite") as conn:
        vid = import_epub(conn, src, books_dir=books, series="S")
        new = reimport_volume(conn, vid, None, books_dir=books).volume_id
        with pytest.raises(StoreError):
            import_epub(conn, src, books_dir=books, series="S")
        # A fixed TXT given to reimport converts too.
        assert reimport_volume(conn, new, src, books_dir=books).kept >= 0


def test_control_characters_never_reach_the_xhtml(tmp_path: Path) -> None:
    got = decode(b"Chapter 1\n\nHello\x07 world\x1a")
    assert got.text == "Chapter 1\n\nHello world"


def test_no_heading_gives_one_chapter() -> None:
    assert [c.title for c in split_chapters("Just a story.\n\nThe end.")] == ["Chương 1"]


def test_written_epub_is_deterministic_and_readable(tmp_path: Path) -> None:
    chapters = split_chapters(NOVEL)
    a = write_epub(tmp_path / "a.epub", chapters, title="T & <b>")
    b = write_epub(tmp_path / "b.epub", chapters, title="T & <b>")
    assert a.read_bytes() == b.read_bytes()
    with zipfile.ZipFile(a) as zf:
        assert zf.namelist()[0] == "mimetype"
        assert zf.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
    book = EpubBook.open(a)
    assert book.title == "T & <b>"
    assert len(book.spine) == 5


def test_probe_reads_content_not_the_name(tmp_path: Path) -> None:
    epub = build_epub(tmp_path / "book.txt", [Chapter("c1.xhtml", "One", "<p>Hi</p>")])
    assert probe(epub.read_bytes(), "book.txt") == "epub"
    mobi = b"\x00" * 60 + b"BOOKMOBI" + b"\x00" * 100
    assert probe(mobi) == "calibre"
    assert probe(b"<?xml version='1.0'?><FictionBook>") == "calibre"
    assert probe(b"Chapter 1\n\nHello") == "txt"
    for bom, codec in ((codecs.BOM_UTF32_LE, "utf-32-le"), (codecs.BOM_UTF32_BE, "utf-32-be")):
        assert probe(bom + "Chapter 1".encode(codec), "book.txt") == "txt"
    for bad in (b"%PDF-1.7\n", b"\xeaDRMION\xee", b"\x00\x01\x02binary\x00"):
        with pytest.raises(UnsupportedFormatError):
            probe(bad)
    # A name claiming a binary format with text inside is a broken book, not a TXT.
    with pytest.raises(EpubError, match="EPUB"):
        probe(b"not a zip", "bad.epub")
    with pytest.raises(FormatError, match="MOBI"):
        probe(b"plain text", "book.mobi")


def test_api_txt_upload_uses_the_uploaded_name(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from yomiflow.interfaces.web.app import create_app
    from yomiflow.usecases.config import Settings

    client = TestClient(create_app(Settings(data_dir=tmp_path / "d")), base_url="http://localhost")
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("Little Novel.txt", NOVEL.encode(), "text/plain")},
        data={"series": "S"},
    )
    assert r.status_code == 201
    with open_db(tmp_path / "d" / "yomiflow.db") as conn:
        assert repo.list_volumes(conn)[0].title == "Little Novel"
    bad = client.post(
        "/api/v1/volumes/import",
        files={"file": ("broken.epub", b"not a zip", "application/epub+zip")},
        data={"series": "S"},
    )
    assert bad.status_code == 422 and "tmp" not in bad.text


def test_cli_imports_a_txt_book_and_refuses_it_twice(tmp_path: Path) -> None:
    src = tmp_path / "Little Novel.txt"
    src.write_text(NOVEL, encoding="utf-8")
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "import", str(src), "--series", "S"]) == 0
    with open_db(Path(data) / "yomiflow.db") as conn:
        vol = repo.list_volumes(conn)[0]
        assert vol.title == "Little Novel"
        assert len(repo.list_chapters(conn, vol.id)) == 5
    # The duplicate guard keys on the TXT itself, so another title does not slip past it.
    assert cli.main(["--data-dir", data, "import", str(src), "--series", "S"]) != 0
    assert (
        cli.main(["--data-dir", data, "import", str(src), "--series", "S", "--title", "Other"]) != 0
    )


def test_cli_bad_encoding_is_a_bad_input_exit(tmp_path: Path) -> None:
    src = tmp_path / "n.txt"
    src.write_text(NOVEL, encoding="utf-8")
    code = cli.main(
        [
            "--data-dir",
            str(tmp_path / "d"),
            "import",
            str(src),
            "--series",
            "S",
            "--encoding",
            "ascii",
        ]
    )
    assert code == cli.ExitCode.BAD_INPUT


def test_missing_calibre_is_explained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: None)
    src = tmp_path / "b.mobi"
    src.write_bytes(b"\x00" * 60 + b"BOOKMOBI" + b"\x00" * 100)
    with pytest.raises(UnsupportedFormatError, match="Calibre"):
        ensure_epub(src, tmp_path / "work")


@pytest.mark.calibre
@pytest.mark.slow
@pytest.mark.skipif(calibre.find_ebook_convert() is None, reason="Calibre not installed")
@pytest.mark.parametrize("ext", [".mobi", ".azw3", ".docx", ".fb2"])
def test_real_calibre_round_trip_imports_the_text(tmp_path: Path, ext: str) -> None:
    """The real Calibre binary (CI job `calibre`): our EPUB → <ext> by Calibre → import."""
    import sqlite3
    import subprocess

    body = "<p>The lighthouse keeper counted seventeen gulls.</p><p>Nobody believed him.</p>"
    fixture = build_epub(tmp_path / "f.epub", [Chapter("c1.xhtml", "Chapter One", body)])
    src = tmp_path / f"book{ext}"
    binary = calibre.find_ebook_convert()
    assert binary is not None
    subprocess.run(
        [binary, str(fixture), str(src)],
        check=True,
        capture_output=True,
        timeout=300,
        env=calibre._calibre_env(),
    )
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "import", str(src), "--series", "S"]) == 0
    with sqlite3.connect(Settings(data_dir=Path(data)).db_path) as conn:
        text = " ".join(r[0] for r in conn.execute("SELECT plain_text FROM segment"))
    assert "seventeen gulls" in text and "Nobody believed him" in text


@pytest.mark.skipif(sys.platform == "win32", reason="fake ebook-convert is a shebang script")
def test_calibre_runs_as_a_process_and_reports_drm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = build_epub(tmp_path / "fixture.epub", [Chapter("c1.xhtml", "One", "<p>Hi</p>")])
    fake = tmp_path / "ebook-convert"
    fake.write_text(
        "#!/usr/bin/env python3\n"
        "import shutil, sys\n"
        # Calibre picks its reader by extension: it must see what the file really is.
        "assert sys.argv[1].endswith('.mobi'), sys.argv[1]\n"
        "if open(sys.argv[1], 'rb').read().endswith(b'LOCKED'):\n"
        "    print('calibre.ebooks.DRMError: This file is locked with DRM', file=sys.stderr)\n"
        "    sys.exit(1)\n"
        f"shutil.copyfile({str(fixture)!r}, sys.argv[2])\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)
    monkeypatch.setenv("YOMIFLOW_EBOOK_CONVERT", str(fake))
    mobi = b"\x00" * 60 + b"BOOKMOBI" + b"\x00" * 100
    # An upload lands in a temp ".epub": the content decides what Calibre is told.
    ok = tmp_path / "upload.epub"
    ok.write_bytes(mobi)
    got = ensure_epub(ok, tmp_path / "work", name="Book.mobi")
    assert got.kind == "calibre" and got.path.read_bytes() == fixture.read_bytes()
    locked = tmp_path / "locked.mobi"
    locked.write_bytes(mobi + b"LOCKED")
    with pytest.raises(DrmError):
        ensure_epub(locked, tmp_path / "work2")
    assert os.environ["YOMIFLOW_EBOOK_CONVERT"] == str(fake)


def test_calibre_strips_virtualenv_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Running YomiFlow from a venv must not leak its bin/ or PYTHON* into system Calibre."""
    import subprocess

    fixture = build_epub(tmp_path / "fixture.epub", [Chapter("c1.xhtml", "One", "<p>Hi</p>")])
    venv_dir = tmp_path / "fake-venv"
    venv_bin = venv_dir / "bin"
    venv_bin.mkdir(parents=True)
    sys_dir = tmp_path / "sys-bin"
    sys_dir.mkdir(parents=True)
    seen: dict[str, str] = {}

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        env = kwargs.get("env")
        assert isinstance(env, dict)
        seen.update(env)
        Path(argv[2]).write_bytes(fixture.read_bytes())
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: str(sys_dir / "ebook-convert"))
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("VIRTUAL_ENV", str(venv_dir))
    monkeypatch.setenv("PYTHONHOME", str(venv_dir))
    monkeypatch.setenv("PYTHONPATH", str(venv_dir / "lib"))
    monkeypatch.setenv(
        "PATH",
        os.pathsep.join([str(venv_bin), str(Path(sys.prefix) / "bin"), str(sys_dir)]),
    )
    calibre.convert(fixture, tmp_path / "out.epub")
    parts = seen.get("PATH", "").split(os.pathsep)
    assert str(venv_bin) not in parts
    assert str(Path(sys.prefix) / "bin") not in parts
    assert str(sys_dir) in parts
    assert "VIRTUAL_ENV" not in seen and "PYTHONHOME" not in seen and "PYTHONPATH" not in seen
