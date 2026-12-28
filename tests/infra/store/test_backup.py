"""Backups with the sqlite backup API, an automatic one before migrations, bible JSON."""

import json
import sqlite3
import stat
import sys
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import fixture_volume

from yomiflow.infra.store import db as store_db
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import _migrations, backup_db, connect
from yomiflow.infra.store.errors import MigrationError
from yomiflow.interfaces import cli


def test_backup_is_a_consistent_copy_that_opens_and_restores(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    seg = repo.list_segments(conn, volume_id=vol)[0]
    repo.set_human_translation(conn, segment_id=seg.id, text="Bản sửa tay.")
    copy = backup_db(conn, tmp_path / "bk" / "copy.db")
    if sys.platform != "win32":
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    repo.set_human_translation(conn, segment_id=seg.id, text="Sửa lần hai.")  # after the copy
    restored = connect(copy)
    tr = repo.get_translations(restored, [seg.id])[seg.id]
    assert tr.text == "Bản sửa tay." and tr.human_locked
    assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    with pytest.raises(FileExistsError):
        backup_db(conn, copy)  # never overwrite an earlier backup


def _v3_database(tmp_path: Path) -> Path:
    """A database that predates migrations 0004 to 0012."""
    db, conn, _vol = fixture_volume(tmp_path)
    conn.close()
    raw = sqlite3.connect(db)
    raw.execute("ALTER TABLE volume DROP COLUMN archived_at")
    raw.execute("ALTER TABLE series DROP COLUMN position")
    raw.execute("DROP TABLE replace_rule")
    raw.execute("DROP TABLE qa_rule_off")
    raw.execute("DROP TABLE batch_job")
    raw.execute("DROP TABLE job_log")
    raw.execute("DROP TABLE bad_reply")
    for column in ("error_code", "error_detail", "attempts", "chapter_id", "scene_id"):
        raw.execute(f"ALTER TABLE llm_call DROP COLUMN {column}")
    raw.execute("ALTER TABLE translation DROP COLUMN raw_text")
    raw.execute("ALTER TABLE job DROP COLUMN outcome")
    raw.execute("ALTER TABLE job DROP COLUMN outcome_data")
    raw.execute("PRAGMA user_version = 3")
    raw.commit()
    raw.close()
    return db


def _good_v3_copy(path: Path) -> bool:
    copy = sqlite3.connect(path)
    try:
        return bool(
            copy.execute("PRAGMA user_version").fetchone()[0] == 3
            and copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            and copy.execute("SELECT COUNT(*) FROM volume").fetchone()[0] == 1
        )
    finally:
        copy.close()


def _half_way(monkeypatch: pytest.MonkeyPatch, error: BaseException) -> None:
    """The copy writes some pages to its file, then ``error`` ends it."""
    real = sqlite3.connect

    class Broken(sqlite3.Connection):
        def backup(self, target: sqlite3.Connection, **_kwargs: Any) -> None:
            file = target.execute("PRAGMA database_list").fetchone()[2]
            Path(file).write_bytes(b"SQLite format 3\x00" + b"\x01" * 8000)
            raise error

    monkeypatch.setattr(sqlite3, "connect", partial(real, factory=Broken))


def test_migration_backs_up_an_existing_database_first(tmp_path: Path) -> None:
    db = _v3_database(tmp_path)
    connect(db).close()  # migrates 3 -> latest
    backups = list(tmp_path.glob("state.db.pre-migration-v3-*.bak"))
    assert len(backups) == 1
    old = sqlite3.connect(backups[0])
    assert old.execute("PRAGMA user_version").fetchone()[0] == 3  # the copy is pre-migration
    assert old.execute("SELECT COUNT(*) FROM volume").fetchone()[0] == 1
    old.close()
    connect(db).close()  # nothing pending: no second backup
    assert len(list(tmp_path.glob("state.db.pre-migration-*.bak"))) == 1
    connect(tmp_path / "new.db").close()  # a brand-new database has nothing to protect
    assert not list(tmp_path.glob("new.db.pre-migration-*"))


def test_a_backup_cut_off_midway_is_never_taken_for_a_good_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _v3_database(tmp_path)
    with monkeypatch.context() as broken:
        _half_way(broken, sqlite3.OperationalError("database or disk is full"))
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            connect(db)
    assert not list(tmp_path.glob("state.db.pre-migration-*"))  # no partial file is left
    assert _good_v3_copy(db)  # and the schema change did not go ahead without a backup
    connect(db).close()
    (made,) = tmp_path.glob("state.db.pre-migration-*")
    assert _good_v3_copy(made)


@pytest.mark.parametrize("bad", ["cut", "empty", "other version", "no pages"])
def test_an_unusable_backup_from_an_earlier_start_is_replaced(tmp_path: Path, bad: str) -> None:
    db = _v3_database(tmp_path)
    connect(db).close()
    (bak,) = tmp_path.glob("state.db.pre-migration-*.bak")
    whole = bak.read_bytes()
    db.write_bytes(whole)  # back to v3, as if the first start had died before migrating
    if bad == "cut":
        bak.write_bytes(whole[: len(whole) // 2])
    elif bad == "empty":
        bak.write_bytes(b"")
    elif bad == "no pages":
        bak.write_bytes(b"\x00" * len(whole))
    else:
        other = sqlite3.connect(bak)
        other.execute("PRAGMA user_version = 2")
        other.close()
    leftover = tmp_path / f"{bak.name}.123.tmp"  # a copy killed midway
    leftover.write_bytes(b"x")
    connect(db).close()
    assert _good_v3_copy(bak)
    assert not leftover.exists()


def _title(path: Path) -> str:
    copy = sqlite3.connect(path)
    try:
        return str(copy.execute("SELECT title FROM volume").fetchone()[0])
    finally:
        copy.close()


def _retitle(path: Path, title: str) -> None:
    raw = sqlite3.connect(path)
    raw.execute("UPDATE volume SET title = ?", (title,))
    raw.commit()
    raw.close()


def test_work_done_after_a_restored_backup_is_backed_up_too(tmp_path: Path) -> None:
    """Upgrade, go back to the copy, keep working in the older app, upgrade again (#186)."""
    db = _v3_database(tmp_path)
    _retitle(db, "first")
    connect(db).close()
    (first,) = tmp_path.glob("state.db.pre-migration-*.bak")
    for title in ("second", "third"):
        db.write_bytes(first.read_bytes())
        _retitle(db, title)
        connect(db).close()
    copies = list(tmp_path.glob("state.db.pre-migration-*.bak"))
    assert sorted(_title(c) for c in copies) == ["first", "second", "third"]
    assert _title(first) == "first"  # an earlier copy is never written over
    assert all(_good_v3_copy(c) for c in copies)

    third, fourth = (first.with_name(first.name.replace(".bak", f".{n}.bak")) for n in (3, 4))
    db.write_bytes(first.read_bytes())
    _retitle(db, "fourth")
    first.unlink()  # moved away by the reader: the newest copy still gets the highest number
    connect(db).close()
    assert not first.exists() and _title(third) == "third" and _title(fourth) == "fourth"


def test_a_copy_in_use_is_not_taken_for_a_broken_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _v3_database(tmp_path)
    _retitle(db, "first")
    connect(db).close()
    (first,) = tmp_path.glob("state.db.pre-migration-*.bak")
    db.write_bytes(first.read_bytes())
    _retitle(db, "second")
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", partial(real, timeout=0.05))
    holder = real(first)
    holder.execute("BEGIN EXCLUSIVE")
    connect(db).close()
    holder.close()
    copies = tmp_path.glob("state.db.pre-migration-*.bak")
    assert sorted(_title(c) for c in copies) == ["first", "second"]


def test_a_migration_that_fails_at_every_start_adds_no_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _v3_database(tmp_path)
    broken = [(n, name, "SELECT nope;" if n == 4 else sql) for n, name, sql in _migrations()]
    monkeypatch.setattr(store_db, "_migrations", lambda: broken)
    for title in ("first", "second"):
        _retitle(db, title)
        for _start in range(3):
            with pytest.raises(MigrationError):
                connect(db)
    copies = tmp_path.glob("state.db.pre-migration-*")
    assert sorted(_title(c) for c in copies) == ["first", "second"]


def test_a_failed_backup_leaves_no_file_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, conn, _vol = fixture_volume(tmp_path)
    conn.close()
    with monkeypatch.context() as broken:
        _half_way(broken, sqlite3.OperationalError("database or disk is full"))
        conn = connect(db)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            backup_db(conn, tmp_path / "bk" / "copy.db")
        conn.close()
    assert list((tmp_path / "bk").iterdir()) == []


def test_cli_backup_and_bible_roundtrip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = ["--data-dir", str(tmp_path / "d")]
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    run = [*data, "--dry-run", "run", str(epub), "--series", "S", "-o", str(tmp_path / "o.epub")]
    assert cli.main(run) == 0
    capsys.readouterr()
    assert cli.main([*data, "backup"]) == 0
    made = Path(capsys.readouterr().out.strip().splitlines()[-1])
    assert made.parent == tmp_path / "d" / "backups" and made.exists()
    out = tmp_path / "bible.json"
    assert cli.main([*data, "bible", "1", "-o", str(out)]) == 0
    bible = json.loads(out.read_text())
    bible["style_notes"] = "giữ -san"
    out.write_text(json.dumps(bible))
    capsys.readouterr()
    assert cli.main([*data, "bible-import", "1", str(out)]) == 0
    assert "imported" in capsys.readouterr().out
    assert cli.main([*data, "bible", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["style_notes"] == "giữ -san"
    out.write_text('{"series": 3}')  # not a bible: refused, nothing changed
    assert cli.main([*data, "bible-import", "1", str(out)]) == 1
    assert "error" in capsys.readouterr().err
    # A valid shape with two characters sharing an id would hand one's pronouns to the other:
    # refused like the API refuses it, and the stored bible stays as it was.
    bible["style_notes"] = "khác"
    bible["characters"] = [{"id": "ren", "name": "Ren"}, {"id": "ren", "name": "Mori"}]
    out.write_text(json.dumps(bible))
    assert cli.main([*data, "bible-import", "1", str(out)]) == 2
    assert "id trùng: ren" in capsys.readouterr().err
    assert cli.main([*data, "bible", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["style_notes"] == "giữ -san"
