import io
import json
import sys
from pathlib import Path

import pytest
from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Character
from yomiflow.content.epub.book import EpubBook
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.usecases.config import Settings


def _epub(tmp_path: Path) -> Path:
    return build_epub(
        tmp_path / "b.epub",
        [Chapter("a.xhtml", "One", SCENE_BREAK_BODY), Chapter("b.xhtml", "Two", CALIBRE_SOUP_BODY)],
        css=CALIBRE_CSS,
    )


def test_address_style_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    # Test report 2026-12-15: the style was required, so the current one could not be seen.
    assert cli.main(["--data-dir", data, "address-style", "1"]) == 0
    assert "address style: modern" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "address-style", "1", "classic"]) == 0
    assert "address style: classic; 0 pairs changed" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", data, "address-style", "1", "medieval"])


def test_inspect_prints_structure(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["--data-dir", str(tmp_path / "d"), "inspect", str(_epub(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "2 chapters" in out and "total: 10 segments, 5 utterances" in out
    assert "cảnh báo" not in out


def test_inspect_reads_a_txt_book_like_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: inspect said "not a readable zip file" for a TXT import took.
    txt = tmp_path / "story.txt"
    txt.write_text("Chapter 1\n\nHello there.\n\nChapter 2\n\nGoodbye.\n", encoding="utf-8")
    assert cli.main(["--data-dir", str(tmp_path / "d"), "inspect", str(txt)]) == 0
    assert "2 chapters" in capsys.readouterr().out


def test_inspect_and_import_warn_about_unsegmented_text(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    body = "<ul>Loose words nobody segments.<li>Inside.</li></ul>"
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "inspect", str(epub)]) == 0
    assert "cảnh báo: OEBPS/Text/c.xhtml: 24/30 chữ cái" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "import", str(epub), "--series", "S"]) == 0
    assert "cảnh báo: OEBPS/Text/c.xhtml" in capsys.readouterr().out


def test_dry_run_end_to_end(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = str(tmp_path / "d")
    out_epub = tmp_path / "vi.epub"
    argv = [
        "--data-dir",
        data,
        "--dry-run",
        "run",
        str(_epub(tmp_path)),
        "--series",
        "S",
        "-o",
        str(out_epub),
    ]
    assert cli.main(argv) == 0
    assert "failed 0" in capsys.readouterr().out
    # Echo lines are English: the book is not tagged Vietnamese (release audit).
    assert EpubBook.open(out_epub).metadata("language") != ["vi"]
    assert cli.main(["--data-dir", data, "list"]) == 0
    assert "S T1  [dry run, not translated]" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "--dry-run", "qa", "1"]) == 0
    assert cli.main(["--data-dir", data, "bible", "1"]) == 0
    assert '"series": "S"' in capsys.readouterr().out


def test_export_warns_when_lines_are_still_english(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: an untranslated volume exported as lang="vi", exit 0, no word.
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main(["--data-dir", data, "export", "1", "-o", str(tmp_path / "vi.epub")]) == 0
    assert "chưa có bản dịch nên vẫn là tiếng Anh" in capsys.readouterr().out


def test_export_warns_when_volume_needs_reimport(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.infra.store.db import connect

    data = tmp_path / "d"
    assert cli.main(["--data-dir", str(data), "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    out = str(tmp_path / "vi.epub")
    conn = connect(data / "yomiflow.db")
    conn.execute("UPDATE volume SET pipeline_version = 0")
    assert cli.main(["--data-dir", str(data), "export", "1", "-o", out]) == 0
    printed = capsys.readouterr().out
    assert "reimport" not in printed and "mọi đoạn vẫn khớp" in printed
    conn.execute("UPDATE volume SET pipeline_version = 0")
    conn.execute("UPDATE segment SET source_hash = 'x' WHERE id = 1")
    conn.close()
    assert cli.main(["--data-dir", str(data), "export", "1", "-o", out]) == 0
    assert "1 đoạn không còn khớp" in capsys.readouterr().out


def test_retranslate_scene_exit_code_reflects_failures(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.usecases import services

    monkeypatch.setattr(
        services, "retranslate_scene", lambda *_a, **_k: RunStats(segments_failed=2)
    )
    data = ["--data-dir", str(tmp_path / "d"), "--yes"]  # paid command off a terminal
    assert cli.main([*data, "retranslate-scene", "1"]) == 1
    monkeypatch.setattr(services, "retranslate_scene", lambda *_a, **_k: RunStats(scenes=1))
    assert cli.main([*data, "retranslate-scene", "1"]) == 0


def test_export_takes_a_vietnamese_title(tmp_path: Path) -> None:
    data = str(tmp_path / "d")
    assert cli.main(["--data-dir", data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    out = tmp_path / "vi.epub"
    assert cli.main(["--data-dir", data, "export", "1", "-o", str(out), "--title", "Tựa"]) == 0
    assert EpubBook.open(out).title == "Tựa"


def test_reimport_with_another_book_asks_for_force(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: reimporting volume 2 of the series over volume 1 replaced it
    # with exit 0, kept the old title and status [translated] while 0/N were translated.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "--dry-run", "run", str(_epub(tmp_path)), "--series", "S"]) == 0
    body = "".join(f"<p>A wholly different paragraph number {i}.</p>" for i in range(12))
    other = build_epub(tmp_path / "v2.epub", [Chapter("x.xhtml", "X", body)], title="Book Two")
    capsys.readouterr()
    assert cli.main([*data, "reimport", "1", str(other)]) == 2
    assert "--force" in capsys.readouterr().err
    assert cli.main([*data, "reimport", "1", str(other), "--force"]) == 0
    assert cli.main([*data, "list"]) == 0
    listed = capsys.readouterr().out
    assert "Book Two" in listed and "[translated]" not in listed


def test_reimport_command_prints_what_was_kept(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = str(tmp_path / "d")
    assert (
        cli.main(
            [
                "--data-dir",
                data,
                "--dry-run",
                "run",
                str(_epub(tmp_path)),
                "--series",
                "S",
                "-o",
                str(tmp_path / "o.epub"),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main(["--data-dir", data, "reimport", "1"]) == 0
    out = capsys.readouterr().out
    assert "volume 2 replaces volume 1" in out and "kept 10" in out
    assert cli.main(["--data-dir", data, "list"]) == 0
    assert "   2  S T1" in capsys.readouterr().out


def test_cli_reports_typed_errors_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # EpubError / StoreError used to escape main() as raw tracebacks.
    data = str(tmp_path / "d")
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not a zip")
    assert cli.main(["--data-dir", data, "import", str(bad), "--series", "S"]) == 7  # bad input
    err = capsys.readouterr().err.strip()
    # Test report 2026-12-15: the class name came before every message; it stays in --json.
    assert err.startswith("lỗi: ") and "EpubError" not in err
    assert cli.main(["--data-dir", data, "export", "99"]) == 1
    assert "lỗi: không tìm thấy tập 99" in capsys.readouterr().err


def test_same_epub_is_not_imported_twice_into_one_series(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d")]
    epub = str(_epub(tmp_path))
    assert cli.main([*data, "import", epub, "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "import", epub, "--series", "S"]) == 1
    err = capsys.readouterr().err
    assert "đã có trong thư viện: tập 1" in err and "--force" in err
    assert cli.main([*data, "import", epub, "--series", "Other"]) == 0  # another series is fine
    assert cli.main([*data, "import", epub, "--series", "S", "--force"]) == 0


def test_an_image_only_book_is_refused_at_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: "0 chapters, 0 segments" imported and "run" reported success.
    epub = build_epub(
        tmp_path / "art.epub", [Chapter("c.xhtml", "", '<p><img src="a.png" alt=""/></p>')]
    )
    assert cli.main(["--data-dir", str(tmp_path / "d"), "import", str(epub), "--series", "S"]) == 7
    assert "không có chữ để dịch" in capsys.readouterr().err


def test_rules_preview_is_named_and_says_nothing_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: "rules … apply" only previewed, which its name did not say.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    for cmd in (["preview"], ["apply"]):
        assert cli.main([*data, "rules", "1", *cmd]) == 0
        assert "preview only, nothing is changed" in capsys.readouterr().out


def test_bible_retranslate_runs_from_the_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: bible-import sent the user to the app although the CLI can do it.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "--dry-run", "run", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    settings = Settings(data_dir=tmp_path / "d")
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, 1).series_id
        bible = load_bible(conn, series)
        bible.characters = [Character(id="rin", name="Rin"), Character(id="aki", name="Aki")]
        save_bible(conn, series, bible)
    # By id or by name, as the notebook shows them; Aki is in the notebook, not in this volume.
    for who in ("rin", "Rin"):
        assert cli.main([*data, "--dry-run", "bible-retranslate", "1", who]) == 0
        out = capsys.readouterr().out
        assert "retranslated " in out and "retranslated 0 scenes" not in out
    assert cli.main([*data, "--dry-run", "bible-retranslate", "1", "aki"]) == 0
    assert "retranslated 0 scenes" in capsys.readouterr().out


def test_bible_retranslate_refuses_an_unknown_character(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # A typo reported "retranslated 0 scenes" and exit 0: an agent took the job as done.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "--dry-run", "run", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "--json", "bible-retranslate", "1", "nobody"]) == 2
    reply = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert reply["ok"] is False and reply["error"]["type"] == "UsageError"
    assert "nobody" in reply["error"]["message"]


def test_list_does_not_call_a_dry_run_translated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "--dry-run", "run", str(_epub(tmp_path)), "--series", "S"]) == 0
    for cmd in (["list"], ["status", "1"]):
        capsys.readouterr()
        assert cli.main([*data, *cmd]) == 0
        out = capsys.readouterr().out
        assert "[dry run, not translated]" in out and "[translated]" not in out
    assert cli.main([*data, "--json", "list"]) == 0
    row = json.loads(capsys.readouterr().out.splitlines()[-1])["data"][0]
    assert row["dry_run"] > 0


def test_bible_import_refuses_a_file_exported_before_the_bible_changed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before: an edited export overwrote whatever changed in the bible meanwhile (a Phase 1
    # merge, an edit in the app) without a word.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    first, second = tmp_path / "a.json", tmp_path / "b.json"
    assert cli.main([*data, "bible", "1", "-o", str(first)]) == 0
    assert cli.main([*data, "bible", "1", "-o", str(second)]) == 0
    for path, notes in ((first, "một"), (second, "hai")):
        bible = json.loads(path.read_text(encoding="utf-8"))
        assert bible["revision"]
        bible["style_notes"] = notes
        path.write_text(json.dumps(bible), encoding="utf-8")
    capsys.readouterr()
    assert cli.main([*data, "bible-import", "1", str(first)]) == 0
    assert cli.main([*data, "bible-import", "1", str(second)]) == 1
    assert "--force" in capsys.readouterr().err
    assert cli.main([*data, "bible", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["style_notes"] == "một"
    assert cli.main([*data, "bible-import", "1", str(second), "--force"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "bible", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["style_notes"] == "hai"


def test_a_shared_notebook_adds_what_the_other_library_lacks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    epub, shared = str(_epub(tmp_path)), tmp_path / "shared.json"

    def library(name: str, **notebook: object) -> list[str]:
        data = ["--data-dir", str(tmp_path / name)]
        assert cli.main([*data, "import", epub, "--series", name]) == 0
        filled = tmp_path / f"{name}.json"
        filled.write_text(json.dumps({"series": name, **notebook}), encoding="utf-8")
        assert cli.main([*data, "bible-import", "1", str(filled), "--force"]) == 0
        return data

    gate = {"source": "Moon Gate", "target": "Cổng Trăng", "evidence": ["QUOTE"]}
    lamp = {"source": "Lamp", "target": "Đèn"}
    theirs = library("theirs", glossary=[gate, lamp], style_notes="Câu dài.")
    mine = library("mine", glossary=[{**gate, "target": "Nguyệt Môn"}])
    assert cli.main([*theirs, "bible", "1", "--share", "-o", str(shared)]) == 0
    assert "QUOTE" not in shared.read_text(encoding="utf-8")
    capsys.readouterr()
    assert cli.main([*mine, "bible-import", "1", str(shared), "--merge"]) == 0
    out = capsys.readouterr().out
    assert "theirs" in out and "Moon Gate (Nguyệt Môn ≠ Cổng Trăng)" in out
    assert cli.main([*mine, "bible", "1"]) == 0
    now = json.loads(capsys.readouterr().out)
    assert [(g["source"], g["target"]) for g in now["glossary"]] == [
        ("Moon Gate", "Nguyệt Môn"),
        ("Lamp", "Đèn"),
    ]
    assert now["style_notes"] == ""
    # A second time there is nothing to add, and that is no error.
    assert cli.main([*mine, "--json", "bible-import", "1", str(shared), "--merge"]) == 0
    result = json.loads(capsys.readouterr().out.splitlines()[-1])["data"]
    assert (result["new"], result["adds"], result["differs"], result["same"]) == (0, 0, 1, 1)
    # Taken for a whole notebook it would be an empty one, and wipe mine.
    assert cli.main([*mine, "bible-import", "1", str(shared)]) == 1
    assert "--merge" in capsys.readouterr().err
    assert cli.main([*mine, "bible", "1"]) == 0
    assert len(json.loads(capsys.readouterr().out)["glossary"]) == 2
    # A whole export is not a shared file.
    assert cli.main([*mine, "bible-import", "1", str(tmp_path / "mine.json"), "--merge"]) == 1
    assert "mine.json" in capsys.readouterr().err


def test_a_file_as_data_dir_and_a_folder_as_output_are_handled(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: a traceback (FileExistsError) and a raw "[Errno 21]".
    afile = tmp_path / "afile"
    afile.write_text("x", encoding="utf-8")
    assert cli.main(["--data-dir", str(afile), "list"]) == 2
    err = capsys.readouterr().err
    assert "không dùng được thư mục dữ liệu" in err and "Traceback" not in err
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    out = tmp_path / "out"
    out.mkdir()
    assert cli.main([*data, "export", "1", "-o", str(out)]) == 0
    assert [p.name for p in out.iterdir()] == ["S - T01 (vi).epub"]


def test_export_pads_the_number_creates_the_folder_and_names_the_series(tmp_path: Path) -> None:
    # Before: T10 sorted before T2, "-o out/" failed when out/ did not exist yet, and
    # reading apps could not group the volumes of a series.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "Kho Sao"]) == 0
    out = tmp_path / "new" / "deeper"
    assert cli.main([*data, "export", "1", "-o", str(out)]) == 0
    made = out / "Kho Sao - T01 (vi).epub"
    assert [p.name for p in out.iterdir()] == [made.name]
    book = EpubBook.open(made)
    assert book.series() == ("Kho Sao", 1)
    named = tmp_path / "elsewhere" / "mine.epub"
    assert cli.main([*data, "export", "1", "-o", str(named)]) == 0
    assert named.is_file()
    bare = tmp_path / "book"  # an existing file without .epub is still a file to overwrite
    bare.write_text("old", encoding="utf-8")
    assert cli.main([*data, "export", "1", "-o", str(bare)]) == 0
    assert bare.is_file() and bare.read_bytes()[:2] == b"PK"


def test_redirected_output_is_utf8_whatever_the_locale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On Windows "yomiflow list > out.txt" wrote cp1252 and crashed on "ệ".
    raw = io.BytesIO()
    redirected = io.TextIOWrapper(raw, encoding="cp1252")
    monkeypatch.setattr(sys, "stdout", redirected)
    data = ["--data-dir", str(tmp_path / "d")]
    epub = build_epub(
        tmp_path / "v.epub", [Chapter("c.xhtml", "C", "<p>Hi.</p>")], title="Tiếng Việt"
    )
    assert cli.main([*data, "import", str(epub), "--series", "S"]) == 0
    assert cli.main([*data, "list"]) == 0
    redirected.flush()
    assert "Tiếng Việt" in raw.getvalue().decode("utf-8")


def test_queue_finds_the_series_whatever_the_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: "queue" matched the series name letter for letter.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "Hoshi Ánh"]) == 0
    assert cli.main([*data, "--dry-run", "queue", "hoshi ánh", "--auto-approve"]) == 0
    assert "translated volumes: [1]" in capsys.readouterr().out


def test_terminal_progress_is_in_english(capsys: pytest.CaptureFixture[str]) -> None:
    # Test report 2026-12-15: "cast list/map" next to "cảnh 1/5" in one run.
    cli.output._progress(0.5, "2/4 Dịch: cảnh 3/5")
    assert "Translate: scene 3/5" in capsys.readouterr().err


def test_translate_and_refine_print_one_readable_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: both printed a raw JSON dict without --json, refine with
    # translate's counters and no word on accepted or refused edits.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    out = capsys.readouterr().out
    assert "translated 10 segments" in out and "{" not in out
    cli.main([*data, "--dry-run", "refine", "1"])
    out = capsys.readouterr().out
    assert "edits accepted" in out and "{" not in out


def test_translate_before_prescan_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: translate ran without a notebook and without a word.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    assert "yomiflow prescan 1" in capsys.readouterr().out
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    assert "yomiflow approve 1" in capsys.readouterr().out


def test_retranslate_lines_says_why_nothing_was_redone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: a locked or unknown line printed "retranslated 0 lines" only.
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import connect

    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    conn = connect(tmp_path / "d" / "yomiflow.db")
    repo.set_human_translation(conn, segment_id=1, text="Bản sửa tay.")
    conn.close()
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "retranslate-lines", "1", "1", "2", "999"]) == 0
    out = capsys.readouterr().out
    assert "1 hand-edited" in out and "1 untranslated" in out and "1 not in volume 1" in out


def test_a_removed_volume_can_be_listed_and_restored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Test report 2026-12-15: a removed volume said "replaced by its replacement", status
    # printed "T-1", and nothing listed or restored it.
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    assert cli.main([*data, "remove", "1"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "status", "1"]) == 0
    out = capsys.readouterr().out
    assert "T-" not in out and "archived" in out
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 1
    err = capsys.readouterr().err
    assert "replacement" not in err and "yomiflow restore 1" in err
    assert cli.main([*data, "list", "--all"]) == 0
    assert "[archived]" in capsys.readouterr().out
    assert cli.main([*data, "restore", "1"]) == 0
    assert cli.main([*data, "list"]) == 0
    assert "S T1" in capsys.readouterr().out


def test_restore_refuses_a_second_copy_and_skips_a_taken_number(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Review 2026-12-15: the same book imported again after "remove" could be restored beside
    # its new copy, splitting the work between two active volumes.
    data = ["--data-dir", str(tmp_path / "d")]
    book = str(_epub(tmp_path))
    assert cli.main([*data, "import", book, "--series", "S"]) == 0
    assert cli.main([*data, "remove", "1"]) == 0
    assert cli.main([*data, "import", book, "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "restore", "1"]) == 1
    assert "tập 2" in capsys.readouterr().err
    # Another book now holds T1: the restored volume takes the next free number.
    assert cli.main([*data, "remove", "2"]) == 0
    body = "".join(f"<p>A wholly different paragraph number {i}.</p>" for i in range(12))
    other = build_epub(tmp_path / "v2.epub", [Chapter("x.xhtml", "X", body)], title="Book Two")
    assert cli.main([*data, "import", str(other), "--series", "S", "--volume", "1"]) == 0
    assert cli.main([*data, "restore", "1"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "list"]) == 0
    assert "S T2" in capsys.readouterr().out
    # A volume a reimport replaced points to its replacement instead.
    assert cli.main([*data, "reimport", "3", str(other)]) == 0
    capsys.readouterr()
    assert cli.main([*data, "restore", "3"]) == 1
    assert "thay bằng tập 4" in capsys.readouterr().err


def test_remove_hides_a_volume_but_keeps_its_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d")]
    assert (
        cli.main(
            [
                *data,
                "--dry-run",
                "run",
                str(_epub(tmp_path)),
                "--series",
                "S",
                "-o",
                str(tmp_path / "o.epub"),
            ]
        )
        == 0
    )
    capsys.readouterr()
    assert cli.main([*data, "remove", "1"]) == 0
    assert "archived" in capsys.readouterr().out
    assert cli.main([*data, "list"]) == 0
    assert "S T1" not in capsys.readouterr().out
    assert cli.main([*data, "--yes", "translate", "1"]) == 1  # an archived volume refuses work
    assert "đã bị gỡ" in capsys.readouterr().err
    from yomiflow.infra.store.db import connect

    conn = connect(tmp_path / "d" / "yomiflow.db")
    assert conn.execute("SELECT COUNT(*) FROM translation").fetchone()[0] > 0


def test_recorder_connection_is_closed_when_dropped(tmp_path: Path) -> None:
    import gc

    from yomiflow.usecases.services.runners import _Recorder

    rec = _Recorder(tmp_path / "x.db", None)
    conn = rec._conn
    del rec
    gc.collect()
    with pytest.raises(Exception, match="closed"):
        conn.execute("SELECT 1")


def test_native_translate_cli(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    data = ["--data-dir", str(tmp_path / "d"), "--dry-run"]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    assert cli.main([*data, "translate", "1", "--core-v2"]) == 0
