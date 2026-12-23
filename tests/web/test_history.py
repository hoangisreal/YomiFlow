"""Per-segment translation history (from translation_attempt) and restore as a hand edit."""

import io
from pathlib import Path

from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases.config import Settings


def _client(tmp_path: Path) -> tuple[TestClient, Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    r = client.post(
        "/api/v1/volumes/import",
        files={"file": ("b.epub", io.BytesIO(epub.read_bytes()), "application/epub+zip")},
        data={"series": "S"},
    )
    assert r.status_code == 201
    return client, settings, int(r.json()["volume_id"])


def test_history_lists_valid_attempts_newest_first(tmp_path: Path) -> None:
    client, settings, vid = _client(tmp_path)
    conn = connect(settings.db_path)
    seg = repo.list_segments(conn, volume_id=vid)[1]
    for text in ("Bản một.", "Bản hai."):
        repo.write_machine_translation(
            conn, segment_id=seg.id, text=text, origin="llm", model="m", cache_key=None
        )
    repo.record_attempt(
        conn,
        segment_id=seg.id,
        text="hỏng",
        origin="llm",
        model="m",
        cache_key=None,
        valid=False,
        error="thiếu thẻ",
    )
    repo.set_human_translation(conn, segment_id=seg.id, text="Bản tay.")
    got = client.get(f"/api/v1/segments/{seg.id}/attempts").json()
    assert [a["text"] for a in got] == ["Bản tay.", "Bản hai.", "Bản một."]  # valid only


def test_restoring_an_attempt_writes_it_as_a_locked_hand_edit(tmp_path: Path) -> None:
    client, settings, vid = _client(tmp_path)
    conn = connect(settings.db_path)
    seg = repo.list_segments(conn, volume_id=vid)[1]
    for text in ("Bản một.", "Bản hai."):
        repo.write_machine_translation(
            conn, segment_id=seg.id, text=text, origin="llm", model="m", cache_key=None
        )
    first = repo.list_attempts(conn, seg.id)[1]
    assert client.post(f"/api/v1/segments/{seg.id}/attempts/{first.id}/restore").status_code == 200
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    assert (tr.text, tr.origin, tr.human_locked) == ("Bản một.", "human", True)
    # the restore itself is history too, and a locked segment stays restorable by hand
    assert repo.list_attempts(conn, seg.id)[0].origin == "human"
    second = repo.list_attempts(conn, seg.id)[1]  # [restored "Bản một.", "Bản hai.", "Bản một."]
    r = client.post(f"/api/v1/segments/{seg.id}/attempts/{second.id}/restore")
    assert r.status_code == 200
    assert repo.get_translations(conn, [seg.id])[seg.id].text == "Bản hai."


def test_restore_refuses_foreign_invalid_or_missing_attempts(tmp_path: Path) -> None:
    client, settings, vid = _client(tmp_path)
    conn = connect(settings.db_path)
    segs = repo.list_segments(conn, volume_id=vid)
    a, b = segs[0], segs[1]
    repo.write_machine_translation(
        conn, segment_id=a.id, text="Của đoạn A.", origin="llm", model="m", cache_key=None
    )
    other = repo.list_attempts(conn, a.id)[0]
    restore = f"/api/v1/segments/{b.id}/attempts/{{}}/restore"
    assert client.post(restore.format(other.id)).status_code == 404  # not its attempt
    repo.record_attempt(
        conn,
        segment_id=b.id,
        text="x",
        origin="llm",
        model="m",
        cache_key=None,
        valid=False,
        error="bad",
    )
    bad = conn.execute(
        "SELECT id FROM translation_attempt WHERE segment_id = ? AND valid = 0", (b.id,)
    ).fetchone()[0]
    assert client.post(restore.format(bad)).status_code == 404
    assert repo.get_translations(conn, [b.id]) == {}
    assert client.post(restore.format(99999)).status_code == 404
    assert client.get("/api/v1/segments/99999/attempts").status_code == 404
