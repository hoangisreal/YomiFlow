"""Backups with the sqlite backup API, an automatic one before migrations, bible JSON."""

import json
import sqlite3
import stat
import sys
from pathlib import Path

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import fixture_volume

from yomiflow import cli
from yomiflow.store import repo
from yomiflow.store.db import backup_db, connect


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


def test_migration_backs_up_an_existing_database_first(tmp_path: Path) -> None:
    db, conn, _vol = fixture_volume(tmp_path)
    conn.close()
    raw = sqlite3.connect(db)  # a database that predates migrations 0004 to 0009
    raw.execute("ALTER TABLE volume DROP COLUMN archived_at")
    raw.execute("DROP TABLE replace_rule")
    raw.execute("DROP TABLE qa_rule_off")
    raw.execute("DROP TABLE batch_job")
    raw.execute("ALTER TABLE translation DROP COLUMN raw_text")
    raw.execute("ALTER TABLE job DROP COLUMN outcome")
    raw.execute("ALTER TABLE job DROP COLUMN outcome_data")
    raw.execute("PRAGMA user_version = 3")
    raw.commit()
    raw.close()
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
