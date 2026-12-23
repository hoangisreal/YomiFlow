"""A --dry-run never passes its echoed English off as a translation."""

import zipfile
from pathlib import Path

import pytest
from support.epub_builder import (
    CALIBRE_CSS,
    CALIBRE_SOUP_BODY,
    SCENE_BREAK_BODY,
    Chapter,
    build_epub,
)

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces import cli
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


def _imported(tmp_path: Path) -> list[str]:
    epub = build_epub(
        tmp_path / "b.epub",
        [Chapter("a.xhtml", "One", SCENE_BREAK_BODY), Chapter("b.xhtml", "Two", CALIBRE_SOUP_BODY)],
        css=CALIBRE_CSS,
    )
    data = ["--data-dir", str(tmp_path / "d")]
    assert cli.main([*data, "import", str(epub), "--series", "S"]) == 0
    return data


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "d")


def test_dry_run_keeps_a_real_translation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _imported(tmp_path)
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    # Stand in for a paid run: same rows and scene sessions, written by a real model.
    conn = connect(tmp_path / "d" / "yomiflow.db")
    conn.execute("UPDATE translation SET model = 'deepseek-flash', text = 'VI ' || text")
    conn.execute("UPDATE scene_turn SET model = 'deepseek-flash'")
    segs = repo.list_segments(conn, volume_id=1)
    attempts = len(repo.list_attempts(conn, 1))
    conn.close()
    capsys.readouterr()
    assert cli.main([*data, "--dry-run", "retranslate-lines", "1", "1", "2"]) == 0
    assert "retranslated 0 lines" in capsys.readouterr().out
    conn = connect(tmp_path / "d" / "yomiflow.db")
    trs = repo.get_translations(conn, [1, 2])
    assert {t.model for t in trs.values()} == {"deepseek-flash"}
    assert all(t.text.startswith("VI ") for t in trs.values())
    assert len(repo.list_attempts(conn, 1)) == attempts  # no echo in the line's history
    conn.close()
    report = services.export(_settings(tmp_path), 1, tmp_path / "vi.epub")
    assert report.applied == len(segs) and report.dry_run == 0


def test_echoed_lines_count_as_untranslated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _imported(tmp_path)
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    capsys.readouterr()
    summary = services.volume_summary(_settings(tmp_path), 1)
    assert (summary.segments, summary.translated, summary.dry_run) == (10, 0, 10)
    assert cli.main([*data, "status", "1"]) == 0
    assert "10 segments hold a --dry-run's English echo" in capsys.readouterr().out
    # Echo rows went through rules and polish: a marker shows whether they reach the book.
    conn = connect(tmp_path / "d" / "yomiflow.db")
    conn.execute("UPDATE translation SET text = 'ZZECHOZZ ' || text")
    conn.close()
    out_epub = tmp_path / "vi.epub"
    assert cli.main([*data, "export", "1", "-o", str(out_epub)]) == 0
    out = capsys.readouterr().out
    assert '"applied": 0' in out and '"dry_run": 10' in out
    assert "10 đoạn chỉ là bản chép tiếng Anh của --dry-run" in out
    with zipfile.ZipFile(out_epub) as zf:
        assert not any(b"ZZECHOZZ" in zf.read(n) for n in zf.namelist())


def test_a_dry_run_says_it_translated_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Release audit: `--dry-run run` wrote an English EPUB tagged dc:language vi and printed
    # "translated N segments" with no warning.
    from yomiflow.content.epub.book import EpubBook

    epub = build_epub(
        tmp_path / "b.epub",
        [Chapter("a.xhtml", "One", SCENE_BREAK_BODY), Chapter("b.xhtml", "Two", CALIBRE_SOUP_BODY)],
        css=CALIBRE_CSS,
    )
    out_epub = tmp_path / "o.epub"
    argv = ["--data-dir", str(tmp_path / "d"), "--dry-run", "run", str(epub), "--series", "S"]
    assert cli.main([*argv, "-o", str(out_epub)]) == 0
    out = capsys.readouterr().out
    assert "translated 10 segments" not in out
    assert "dry run: 10 segments echoed in English (not translated)" in out
    assert "cảnh báo: 10 đoạn chỉ là bản chép tiếng Anh của --dry-run" in out
    assert EpubBook.open(out_epub).metadata("language") != ["vi"]


def test_a_dry_prescan_leaves_a_real_notebook_alone(tmp_path: Path) -> None:
    # Release audit: --dry-run prescan after a real one dropped the pending address pairs and
    # withdrew "approved"; the next real run then had to read ahead (and pay) again.
    from yomiflow.content.bible.io import load_bible, save_bible
    from yomiflow.content.bible.model import Character, Edge

    data = _imported(tmp_path)
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    conn = connect(tmp_path / "d" / "yomiflow.db")
    # Stand in for a paid Phase 1: a real result with one pair waiting for review, approved.
    conn.execute("UPDATE event SET payload = json_set(payload, '$.dry_run', json('false'))")
    bible = load_bible(conn, 1)
    bible.characters += [Character(id="ren", name="Ren"), Character(id="sora", name="Sora")]
    bible.edges.append(
        Edge(src="ren", dst="sora", self_term="tớ", other_term="cậu", source_volume=1)
    )
    save_bible(conn, 1, bible)
    assert repo.approve_bible(conn, 1)
    conn.close()
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    conn = connect(tmp_path / "d" / "yomiflow.db")
    assert [(e.src, e.dst, e.status) for e in load_bible(conn, 1).edges] == [
        ("ren", "sora", "proposed")
    ]
    assert repo.bible_approved(conn, 1)
    assert repo.prescan_done(conn, 1, dry_run=False) is not None
    conn.close()


def test_an_override_over_an_echo_is_the_users_text(tmp_path: Path) -> None:
    # Reimport turns a carried echo row into an override; unlocked later, it must not look
    # like an echo again (export would skip the user's text).
    data = _imported(tmp_path)
    assert cli.main([*data, "--dry-run", "prescan", "1"]) == 0
    assert cli.main([*data, "--dry-run", "translate", "1"]) == 0
    conn = connect(tmp_path / "d" / "yomiflow.db")
    seg = repo.get_segment(conn, 1)
    conn.execute(
        "INSERT INTO human_override (series_id, source_hash, text) VALUES (1, ?, ?)",
        (seg.source_hash, "Bản của người dùng."),
    )
    assert repo.apply_overrides(conn, volume_id=1) == 1
    repo.unlock_translation(conn, segment_id=1)
    tr = repo.get_translations(conn, [1])[1]
    assert tr.text == "Bản của người dùng." and not repo.is_dry_run(tr)
    conn.close()
