"""Repository QA filters, legacy dismissal fingerprinting, job updates and cost estimation."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from support.yf_helpers import fixture_volume

from yomiflow.infra.store import repo
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.estimate import estimate_volume, phase1_cost, phase2_cost


def test_filter_qa_issues_narrows_by_severity_code_and_chapter(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    chapters = repo.list_chapters(conn, vol)
    segs = repo.list_segments(conn, volume_id=vol)
    seg_by_id = {s.id: s for s in segs}
    s_ch1 = next(s for s in segs if s.chapter_id == chapters[0].id)
    s_ch2 = next(s for s in segs if s.chapter_id == chapters[1].id)

    issues = [
        repo.QaIssueRow(
            id=1,
            volume_id=vol,
            segment_id=s_ch1.id,
            severity="error",
            code="echo",
            message="a",
            resolved=False,
            created_at="2026-01-01",
        ),
        repo.QaIssueRow(
            id=2,
            volume_id=vol,
            segment_id=s_ch1.id,
            severity="warning",
            code="pronoun",
            message="b",
            resolved=False,
            created_at="2026-01-01",
        ),
        repo.QaIssueRow(
            id=3,
            volume_id=vol,
            segment_id=s_ch2.id,
            severity="warning",
            code="english",
            message="c",
            resolved=False,
            created_at="2026-01-01",
        ),
        repo.QaIssueRow(
            id=4,
            volume_id=vol,
            segment_id=None,
            severity="warning",
            code="bible_suspect",
            message="d",
            resolved=False,
            created_at="2026-01-01",
        ),
    ]
    assert [i.id for i in repo.filter_qa_issues(issues, seg_by_id)] == [1, 2, 3, 4]
    assert [i.id for i in repo.filter_qa_issues(issues, seg_by_id, severity="error")] == [1]
    assert [i.id for i in repo.filter_qa_issues(issues, seg_by_id, code="english")] == [3]
    # Volume-level issues (segment_id=None) are excluded when filtering by a specific chapter.
    assert [i.id for i in repo.filter_qa_issues(issues, seg_by_id, chapter_id=chapters[0].id)] == [
        1,
        2,
    ]
    assert [
        i.id
        for i in repo.filter_qa_issues(
            issues, seg_by_id, severity="warning", code="pronoun", chapter_id=chapters[0].id
        )
    ] == [2]


def test_resolve_qa_issue_backfills_legacy_null_fingerprint_and_ignores_missing(
    tmp_path: Path,
) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    seg = repo.list_segments(conn, volume_id=vol)[0]
    repo.write_machine_translation(
        conn, segment_id=seg.id, text="Chào.", origin="llm", model="m", cache_key=None
    )
    # Simulate a pre-migration-0003 row with fingerprint=NULL.
    cur = conn.execute(
        "INSERT INTO qa_issue(volume_id, segment_id, severity, code, message, fingerprint) "
        "VALUES (?, ?, 'warning', 'english', 'msg', NULL)",
        (vol, seg.id),
    )
    issue_id = int(cur.lastrowid or 0)
    repo.resolve_qa_issue(conn, issue_id)
    row = conn.execute(
        "SELECT resolved, fingerprint FROM qa_issue WHERE id = ?", (issue_id,)
    ).fetchone()
    assert row["resolved"] == 1 and row["fingerprint"]
    # Missing issue id is a safe no-op.
    repo.resolve_qa_issue(conn, 999_999)


def test_prescan_done_distinguishes_dry_run_and_job_updates_are_atomic(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    assert repo.prescan_done(conn, vol, dry_run=False) is None
    repo.add_event(conn, volume_id=vol, kind="prescan.done", payload={"dry_run": True})
    assert repo.prescan_done(conn, vol, dry_run=False) is None
    assert repo.prescan_done(conn, vol, dry_run=True) == {"dry_run": True}

    jid = repo.start_job(conn, volume_id=vol, kind="translate")
    repo.update_job(conn, jid, progress=0.5, message="half", status="running")
    running = repo.get_job(conn, jid)
    assert running.status == "running" and running.finished_at is None and running.progress == 0.5
    repo.update_job(
        conn, jid, status="done", outcome="translate", outcome_data={"written": 4, "failed": 0}
    )
    done = repo.get_job(conn, jid)
    assert done.status == "done" and done.finished_at is not None
    assert done.outcome == "translate" and done.outcome_data == {"written": 4, "failed": 0}


def test_estimate_cost_handles_unknown_local_and_priced_models(tmp_path: Path) -> None:
    peak = datetime(2026, 12, 21, 2, 0, tzinfo=UTC)
    assert phase2_cost("unknown-model", 10_000, now=peak) is None
    priced = phase2_cost("deepseek-flash", 10_000, now=peak, vendor="deepseek")
    assert priced is not None and priced > 0

    local_settings = Settings(
        data_dir=tmp_path,
        prescan_map=ModelChoice.parse("ollama:qwen3:8b"),
        prescan_reduce=ModelChoice.parse("ollama:qwen3:8b"),
    )
    assert phase1_cost(local_settings, 10_000, now=peak) == 0.0

    unknown_settings = Settings(
        data_dir=tmp_path,
        prescan_map=ModelChoice.parse("deepseek:unknown-future-model"),
        prescan_reduce=ModelChoice.parse("deepseek:deepseek-flash"),
    )
    assert phase1_cost(unknown_settings, 10_000, now=peak) is None

    _db, conn, vol = fixture_volume(tmp_path)
    # Paid estimate ignores dry-run echo translations so remaining tokens stay > 0.
    seg = repo.list_segments(conn, volume_id=vol)[0]
    repo.write_machine_translation(
        conn, segment_id=seg.id, text=seg.source_text, origin="llm", model="echo", cache_key=None
    )
    paid_est = estimate_volume(conn, Settings(data_dir=tmp_path), vol, now=peak)
    dry_est = estimate_volume(conn, Settings(data_dir=tmp_path).all_on("echo"), vol, now=peak)
    assert paid_est.untranslated_tokens > dry_est.untranslated_tokens


def test_taking_back_a_hand_edit_only_touches_the_line_that_edit_left(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    line = repo.list_segments(conn, volume_id=vol)[0].id

    def now() -> repo.TranslationRow:
        return repo.get_translations(conn, [line])[line]

    repo.write_machine_translation(
        conn, segment_id=line, text="Máy.", origin="llm", model="m", cache_key="k"
    )
    before = now()
    repo.set_human_translation(conn, segment_id=line, text="Đề nghị.")
    written = now()

    def take_back() -> bool:
        return repo.take_back_hand_edit(conn, written=written, before=before, override_before=None)

    # The same words typed again are a later choice of the reader, not the one being undone.
    repo.set_human_translation(conn, segment_id=line, text="Đề nghị.")
    conn.execute("UPDATE translation SET locked_at = 'later' WHERE segment_id = ?", (line,))
    assert not take_back()
    repo.set_human_translation(conn, segment_id=line, text="Của tôi.")
    assert not take_back() and (now().text, now().human_locked) == ("Của tôi.", True)

    repo.set_human_translation(conn, segment_id=line, text="Đề nghị.")
    written = now()
    repo.set_translation_notes(conn, segment_id=line, notes="ghi chú sau đó")
    assert take_back()
    back = now()
    assert (back.text, back.origin, back.model, back.human_locked) == ("Máy.", "llm", "m", False)
    assert back.notes == "ghi chú sau đó"
    assert repo.list_attempts(conn, line)[-1].text == "Máy."
