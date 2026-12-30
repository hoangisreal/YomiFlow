import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect, migrate
from yomiflow.infra.store.errors import HumanLockedError, MigrationError


@pytest.fixture
def conn(tmp_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(tmp_path / "state.db")
    yield c
    c.close()


def _volume(
    conn: sqlite3.Connection, *, ordinal: int = 1, texts: tuple[str, ...] = ("Hi.", "Bye.")
) -> tuple[int, list[int]]:
    series = repo.get_or_create_series(conn, name="Fixture")
    vol = repo.create_volume(
        conn, series_id=series, ordinal=ordinal, title="V", source_path="x.epub", source_sha256="0"
    )
    ch = repo.add_chapter(
        conn, volume_id=vol, ordinal=1, doc_path="a.xhtml", title="A", token_estimate=5
    )
    sc = repo.add_scene(conn, chapter_id=ch, ordinal=1, token_estimate=5)
    ids = [
        repo.add_segment(
            conn,
            volume_id=vol,
            chapter_id=ch,
            scene_id=sc,
            ordinal=i + 1,
            doc_path="a.xhtml",
            doc_index=i,
            kind="text",
            source_text=t,
            plain_text=t,
            source_hash=f"h-{t}",
        )
        for i, t in enumerate(texts)
    ]
    return vol, ids


def _machine(conn: sqlite3.Connection, seg: int, text: str, key: str | None = None) -> None:
    repo.write_machine_translation(
        conn, segment_id=seg, text=text, origin="llm", model="m", cache_key=key
    )


def test_migrate_is_idempotent(conn: sqlite3.Connection) -> None:
    assert migrate(conn) == 12
    assert migrate(conn) == 12


def test_a_database_from_a_newer_yomiflow_is_refused(tmp_path: Path) -> None:
    # Audit 2026-12-13: an older app ran on a newer schema without a word.
    connect(tmp_path / "state.db").close()
    raw = sqlite3.connect(tmp_path / "state.db")
    raw.execute("PRAGMA user_version = 99")
    raw.commit()
    raw.close()
    with pytest.raises(MigrationError, match="YomiFlow mới hơn"):
        connect(tmp_path / "state.db")
    # The refused connection is closed, so the file can be replaced at once (Windows).
    (tmp_path / "state.db").rename(tmp_path / "moved.db")


def _v2_database(path: Path) -> None:
    from importlib import resources

    raw = sqlite3.connect(path)
    folder = resources.files("yomiflow.infra.store") / "migrations"
    for name in ("0001_init.sql", "0002_pipeline_version.sql"):
        raw.executescript((folder / name).read_text(encoding="utf-8"))
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()


def test_processes_opening_an_old_database_together_migrate_it_once(tmp_path: Path) -> None:
    # Audit 2026-12-13: sidecar + CLI opening the DB first after an upgrade both read the old
    # version; the second died on "table already exists" or on the backup already existing.
    db = tmp_path / "state.db"
    _v2_database(db)
    start = threading.Barrier(6)
    errors: list[BaseException] = []

    def open_it() -> None:
        start.wait()
        try:
            connect(db).close()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=open_it) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(list(tmp_path.glob("state.db.pre-migration-*.bak"))) == 1
    with closing(connect(db)) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 12


def test_volume_pipeline_version_defaults_to_unknown(conn: sqlite3.Connection) -> None:
    vol, _ = _volume(conn)
    assert repo.get_volume(conn, vol).pipeline_version == 0
    series = repo.get_or_create_series(conn, name="Fixture")
    stamped = repo.create_volume(
        conn,
        series_id=series,
        ordinal=2,
        title="V2",
        source_path="y.epub",
        source_sha256="1",
        pipeline_version=7,
    )
    assert repo.get_volume(conn, stamped).pipeline_version == 7


def test_translations_are_stored_precomposed(conn: sqlite3.Connection) -> None:
    import unicodedata

    _vol, (a, b) = _volume(conn)
    decomposed = unicodedata.normalize("NFD", "Tiếng Việt")
    _machine(conn, a, decomposed, key="k-a")
    repo.set_human_translation(conn, segment_id=b, text=decomposed)
    trs = repo.get_translations(conn, [a, b])
    assert trs[a].text == trs[b].text == "Tiếng Việt" != decomposed


def test_human_lock_survives_rerun_and_retranslate(conn: sqlite3.Connection) -> None:
    _, (a, b) = _volume(conn)
    _machine(conn, a, "Chào.", key="k-a")
    repo.set_human_translation(conn, segment_id=a, text="Chào cậu.")
    # 1) a pipeline re-run tries to write machine text: refused, text unchanged
    with pytest.raises(HumanLockedError):
        _machine(conn, a, "Xin chào.", key="k-a2")
    # 2) cascade re-translation clears machine output first: the locked row is kept
    assert repo.clear_machine_translations(conn, segment_ids=[a, b]) == 0
    # 3) the refused text never entered the cache
    assert repo.cache_get(conn, "k-a2") is None
    tr = repo.get_translations(conn, [a])[a]
    assert (tr.text, tr.origin, tr.human_locked) == ("Chào cậu.", "human", True)


def test_sql_trigger_blocks_direct_machine_update(conn: sqlite3.Connection) -> None:
    _, (a, _) = _volume(conn)
    repo.set_human_translation(conn, segment_id=a, text="Tay.")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE translation SET text = 'x', origin = 'llm' WHERE segment_id = ?", (a,))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM translation WHERE segment_id = ?", (a,))


def test_attempts_are_append_only(conn: sqlite3.Connection) -> None:
    _, (a, _) = _volume(conn)
    _machine(conn, a, "Một.")
    _machine(conn, a, "Hai.")
    assert conn.execute("SELECT COUNT(*) FROM translation_attempt").fetchone()[0] == 2
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM translation_attempt")


def test_machine_cache_round_trip(conn: sqlite3.Connection) -> None:
    _, (a, _) = _volume(conn)
    key = repo.cache_key(source_text="Hi.", prompt_version="v1", model="m", context_hash="c")
    assert key != repo.cache_key(
        source_text="Hi.", prompt_version="v2", model="m", context_hash="c"
    )
    _machine(conn, a, "Chào.", key=key)
    entry = repo.cache_get(conn, key)
    assert entry is not None and entry.text == "Chào."


def test_override_applies_across_volumes_and_unlock(conn: sqlite3.Connection) -> None:
    line = "Hi there, it has been a very long time since we last met."
    _, (a, _) = _volume(conn, texts=(line, "Bye."))
    repo.set_human_translation(conn, segment_id=a, text="Chào nhé.")
    vol2, (c, d) = _volume(conn, ordinal=2, texts=(line, "Other."))
    assert repo.apply_overrides(conn, volume_id=vol2) == 1
    tr = repo.get_translations(conn, [c, d])
    assert tr[c].text == "Chào nhé." and tr[c].origin == "override" and tr[c].human_locked
    assert d not in tr
    repo.unlock_translation(conn, segment_id=c)
    _machine(conn, c, "Máy.")
    assert repo.get_translations(conn, [c])[c].text == "Máy."


def test_the_number_of_a_deleted_event_is_never_handed_out_again(conn: sqlite3.Connection) -> None:
    # A job hears of a stop by the events after the last one it saw: with the numbers of deleted
    # ones given out again it went on, and on paying.
    vol, _ = _volume(conn)
    for n in range(3):
        repo.add_event(conn, volume_id=vol, kind="answer", payload={"n": n})
    seen = repo.last_event_id(conn)
    repo.delete_events(conn, volume_id=vol, kind="answer")
    assert repo.list_events(conn, volume_id=vol, kind="answer") == []
    assert "answer" not in str(conn.execute("SELECT kind, payload FROM event").fetchall())
    repo.add_event(conn, volume_id=vol, kind="stop", payload={})
    assert len(repo.events_after(conn, after_id=seen, kind="stop")) == 1
    for n in range(2):
        repo.replace_event(conn, volume_id=vol, kind="state", payload={"n": n})
    assert repo.list_events(conn, volume_id=vol, kind="state") == [{"n": 1}]


def test_cost_qa_and_jobs(conn: sqlite3.Connection) -> None:
    vol, (a, _) = _volume(conn)
    repo.record_llm_call(
        conn, volume_id=vol, purpose="t", provider="mock", model="m", input_tokens=10, cost_usd=0.5
    )
    assert repo.volume_cost(conn, vol).cost_usd == 0.5
    assert repo.volume_cost(conn).calls == 1
    repo.replace_qa_issues(conn, volume_id=vol, issues=[(a, "warning", "len", "short")])
    issues = repo.list_qa_issues(conn, volume_id=vol)
    assert [(i.segment_id, i.code) for i in issues] == [(a, "len")]
    repo.resolve_qa_issue(conn, issues[0].id)
    assert repo.list_qa_issues(conn, volume_id=vol) == []
    job = repo.start_job(conn, volume_id=vol, kind="translate")
    assert repo.get_job(conn, job).outcome is None
    assert repo.running_jobs(conn) == [job]
    assert repo.fail_stale_job(conn, job) and not repo.fail_stale_job(conn, job)
    stale = repo.get_job(conn, job)
    assert (stale.status, stale.outcome, stale.outcome_data) == ("failed", "interrupted", {})
    entries, _ = repo.list_job_log(conn, job)
    assert entries[-1].message == "interrupted"  # a dead job closes its history too


def test_a_series_name_typed_or_pasted_from_macos_is_one_series(conn: sqlite3.Connection) -> None:
    # Test report 2026-12-15: an NFD name (pasted on macOS) made a second "Hoshizora Ánh Sao".
    import unicodedata

    name = "Hoshizora Ánh Sao"
    nfc = repo.get_or_create_series(conn, name=name)
    assert repo.get_or_create_series(conn, name=unicodedata.normalize("NFD", name)) == nfc
    conn.execute("INSERT INTO series (name) VALUES (?)", (unicodedata.normalize("NFD", "Đêm"),))
    old = repo.get_or_create_series(conn, name="Đêm")  # a row stored decomposed before the fix
    assert [s.id for s in repo.list_series(conn)].count(old) == 1
    assert len(repo.list_series(conn)) == 2


def test_qa_issue_numbers_are_never_handed_out_again(conn: sqlite3.Connection) -> None:
    # Test report 2026-12-15: a QA rerun reused deleted ids, so "Bỏ qua" on a stale list
    # dismissed another finding that now had the same number.
    vol, (a, b) = _volume(conn)
    repo.replace_qa_issues(
        conn, volume_id=vol, issues=[(a, "warning", "len", "x"), (b, "error", "echo", "y")]
    )
    first = {i.id for i in repo.list_qa_issues(conn, volume_id=vol)}
    repo.replace_qa_issues(conn, volume_id=vol, issues=[(b, "error", "english", "z")])
    second = {i.id for i in repo.list_qa_issues(conn, volume_id=vol)}
    assert second and not first & second


def test_job_outcome_round_trips(conn: sqlite3.Connection) -> None:
    vol, _ = _volume(conn)
    job = repo.start_job(conn, volume_id=vol, kind="translate")
    data: dict[str, int | str] = {"written": 3, "cached": 0, "failed": 1, "detail": "Lỗi: ✓"}
    repo.update_job(conn, job, status="done", outcome="translate", outcome_data=data)
    row = repo.get_job(conn, job)
    assert (row.outcome, row.outcome_data) == ("translate", data)
    assert repo.list_jobs(conn, volume_id=vol)[0] == row
    for bad in ("not json", "[]", "null"):  # one bad row would break the whole job stream
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE job SET outcome_data = ? WHERE id = ?", (bad, job))


def test_job_log_keeps_a_paged_bounded_history(conn: sqlite3.Connection) -> None:
    vol, _ = _volume(conn)
    job = repo.start_job(conn, volume_id=vol, kind="translate")
    for n in range(1, 1006):
        repo.update_job(conn, job, progress=n / 1005, message=f"m{n}", log=True)
    count = conn.execute("SELECT COUNT(*) FROM job_log WHERE job_id = ?", (job,)).fetchone()[0]
    assert count == 1000  # the five oldest lines were pruned
    entries, has_more = repo.list_job_log(conn, job, limit=500)
    assert [e.message for e in entries] == [f"m{n}" for n in range(506, 1006)]
    assert has_more is True
    older, more = repo.list_job_log(conn, job, before_id=entries[0].id, limit=500)
    assert [e.message for e in older] == [f"m{n}" for n in range(6, 506)]
    assert more is False


def test_short_lines_are_not_reused_across_volumes(conn: sqlite3.Connection) -> None:
    long_line = "This sentence is long enough to be reused across volumes."
    _, (a, b) = _volume(conn, texts=("Yes.", long_line))
    repo.set_human_translation(conn, segment_id=a, text="Vâng.")
    repo.set_human_translation(conn, segment_id=b, text="Câu dài được dùng lại.")
    vol2, (c, d) = _volume(conn, ordinal=2, texts=("Yes.", long_line))
    assert repo.apply_overrides(conn, volume_id=vol2) == 1
    assert set(repo.get_translations(conn, [c, d])) == {d}


def test_dismissed_qa_issue_stays_dismissed_until_translation_changes(
    conn: sqlite3.Connection,
) -> None:
    # Every QA run used to re-insert all findings, so "Bỏ qua" never stuck.
    vol, (a, b) = _volume(conn)
    _machine(conn, a, "Chào.")
    _machine(conn, b, "Tạm biệt.")
    found = [(a, "warning", "pronoun", "cậu → tôi"), (b, "warning", "length", "ngắn")]
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)
    first = repo.list_qa_issues(conn, volume_id=vol)
    dismissed = next(i for i in first if i.segment_id == a)
    repo.resolve_qa_issue(conn, dismissed.id)
    # rerun QA with identical findings: the dismissed one does not come back
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)
    assert [i.segment_id for i in repo.list_qa_issues(conn, volume_id=vol)] == [b]
    repo.replace_qa_issues(conn, volume_id=vol, issues=found[:1], segment_ids=[a])
    assert [i.segment_id for i in repo.list_qa_issues(conn, volume_id=vol)] == [b]
    # a different message on the same segment is a new finding
    other = [(a, "warning", "pronoun", "tớ → tôi")]
    repo.replace_qa_issues(conn, volume_id=vol, issues=other, segment_ids=[a])
    assert any(i.segment_id == a for i in repo.list_qa_issues(conn, volume_id=vol))
    # the translation changed: the same finding is shown again
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)
    assert [i.segment_id for i in repo.list_qa_issues(conn, volume_id=vol)] == [b]
    repo.clear_machine_translations(conn, segment_ids=[a])
    _machine(conn, a, "Chào cậu.")
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)
    assert sorted(i.segment_id or 0 for i in repo.list_qa_issues(conn, volume_id=vol)) == [a, b]


def test_dismissed_untranslated_error_returns_when_text_is_missing_again(
    conn: sqlite3.Connection,
) -> None:
    vol, (a, _b) = _volume(conn)
    missing = [(a, "error", "untranslated", "Chưa có bản dịch")]
    repo.replace_qa_issues(conn, volume_id=vol, issues=missing)
    repo.resolve_qa_issue(conn, repo.list_qa_issues(conn, volume_id=vol)[0].id)
    # no translation to anchor the dismissal on: an untranslated segment is never hidden
    repo.replace_qa_issues(conn, volume_id=vol, issues=missing)
    assert [i.code for i in repo.list_qa_issues(conn, volume_id=vol)] == ["untranslated"]


def test_fingerprint_uses_the_text_qa_checked(conn: sqlite3.Connection) -> None:
    # A translation written between QA reading it and storing findings must not inherit them.
    vol, (a, _b) = _volume(conn)
    _machine(conn, a, "Mới.")
    found = [(a, "warning", "length", "ngắn")]
    repo.replace_qa_issues(conn, volume_id=vol, issues=found, checked={a: "Cũ."})
    repo.resolve_qa_issue(conn, repo.list_qa_issues(conn, volume_id=vol)[0].id)
    repo.replace_qa_issues(conn, volume_id=vol, issues=found)  # checks "Mới." this time
    assert len(repo.list_qa_issues(conn, volume_id=vol)) == 1


def test_v2_database_upgrades_and_old_dismissals_get_a_fingerprint(tmp_path: Path) -> None:
    from importlib import resources

    raw = sqlite3.connect(tmp_path / "old.db")
    folder = resources.files("yomiflow.infra.store") / "migrations"
    for name in ("0001_init.sql", "0002_pipeline_version.sql"):
        raw.executescript((folder / name).read_text(encoding="utf-8"))
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()
    c = connect(tmp_path / "old.db")
    vol, (a, _b) = _volume(c)
    _machine(c, a, "Chào.")
    assert migrate(c) == 12
    found = [(a, "warning", "pronoun", "cậu → tôi")]
    # a row stored before 0003 has no fingerprint; dismissing it fills one in
    c.execute(
        "INSERT INTO qa_issue (volume_id, segment_id, severity, code, message) "
        "VALUES (?, ?, ?, ?, ?)",
        (vol, a, *found[0][1:]),
    )
    old = repo.list_qa_issues(c, volume_id=vol)[0]
    repo.resolve_qa_issue(c, old.id)
    repo.replace_qa_issues(c, volume_id=vol, issues=found)
    assert repo.list_qa_issues(c, volume_id=vol) == []
    c.close()
