"""Tests for autonomous AI review, Lock-on-Clean Auto-Resolve, and MAS-LitEval audit (ADR-0023)."""

from __future__ import annotations

import json
from pathlib import Path

from support.epub_builder import Chapter, build_epub

from yomiflow import services
from yomiflow.bible.io import load_bible, save_bible
from yomiflow.bible.model import Character, Edge
from yomiflow.config import Settings
from yomiflow.llm.mock import MockProvider
from yomiflow.llm.pricing import Budget
from yomiflow.llm.runtime import LLMRunner
from yomiflow.llm.types import LLMRequest
from yomiflow.project import import_epub
from yomiflow.qa import checks as qa_checks
from yomiflow.store import repo
from yomiflow.store.db import open_db, transaction
from yomiflow.translate import reviewer


def _setup_volume(tmp_path: Path) -> tuple[Settings, int, list[repo.SegmentRow]]:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [
            Chapter(
                "ch01.xhtml",
                "Chapter One",
                "<h1>Chapter One</h1>"
                "<p>Rin greeted Tomo warmly.</p>"
                "<p>“How are you doing today?” Rin asked.</p>"
                "<p>“I am fine, thank you,” Tomo replied.</p>",
            )
        ],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="ReviewSeries")
        series_id = repo.get_volume(conn, vol).series_id
        bible = load_bible(conn, series_id)
        bible.characters = [
            Character(id="rin", code="Rn", name="Rin", gender="female"),
            Character(id="tomo", code="Tm", name="Tomo", gender="male"),
        ]
        bible.edges = [
            Edge(
                src="rin",
                dst="tomo",
                self_term="tớ",
                other_term="cậu",
                status="confirmed",
            )
        ]
        save_bible(conn, series_id, bible)
        segs = repo.list_segments(conn, volume_id=vol)
        with transaction(conn):
            # seg 0: heading, seg 1: narration, seg 2: bad pronoun ("tôi"), seg 3: human_locked
            repo.write_machine_translation(
                conn,
                segment_id=segs[0].id,
                text="Chương Một",
                origin="llm",
                model="mock",
                cache_key=None,
                notes="",
            )
            repo.write_machine_translation(
                conn,
                segment_id=segs[1].id,
                text="Rin chào Tomo niềm nở.",
                origin="llm",
                model="mock",
                cache_key=None,
                notes="",
            )
            repo.write_machine_translation(
                conn,
                segment_id=segs[2].id,
                text="“Hôm nay cậu thế nào?” Rin hỏi tôi.",
                origin="llm",
                model="mock",
                cache_key=None,
                notes="⟦2#1|Rn>Tm⟧",
            )
            repo.set_human_translation(
                conn,
                segment_id=segs[3].id,
                text="“Tôi ổn, cảm ơn cậu,” Tomo đáp.",
            )
        qa_checks.run_qa(conn, vol)
    return settings, vol, segs


def test_resolve_fixes_dismisses_and_never_touches_human_locked(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    # Seed an explicit open warning on seg 1 (dismiss) and seg 2 (fix) and seg 3 (locked, skipped).
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[
                (segs[1].id, "warning", "english", "từ còn sót giả"),
                (segs[2].id, "warning", "pronoun", "Rin→Tomo dùng tôi thay vì tớ"),
                (segs[3].id, "warning", "pronoun", "locked line should never be touched"),
            ],
        )

    def responder(req: LLMRequest) -> str:
        text = req.messages[-1].content
        if "CẦN XỬ LÝ" in text:
            return json.dumps(
                {
                    "decisions": [
                        {
                            "ordinal": segs[1].ordinal,
                            "action": "dismiss",
                            "text": None,
                            "reason": "Cảnh báo nhầm, câu tiếng Việt tự nhiên.",
                        },
                        {
                            "ordinal": segs[2].ordinal,
                            "action": "fix",
                            "text": "“Hôm nay cậu thế nào?” Rin hỏi.",
                            "reason": "Bỏ đại từ lệch bảng xưng hô.",
                        },
                        {
                            "ordinal": segs[3].ordinal,
                            "action": "fix",
                            "text": "KHÔNG ĐƯỢC GHI ĐÈ",
                            "reason": "thử đè dòng khóa tay",
                        },
                    ]
                }
            )
        return "{}"

    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    actions, rejected, rounds_run = reviewer.resolve_open_issues(
        settings.db_path, runner, "mock-model", vol, max_rounds=2
    )
    assert rounds_run >= 1
    assert rejected == 0
    by_seg = {a.segment_id: a for a in actions}
    assert by_seg[segs[1].id].action == "dismiss"
    assert by_seg[segs[2].id].action == "fix"
    assert segs[3].id not in by_seg  # human_locked never sent or edited

    with open_db(settings.db_path) as conn:
        trs = repo.get_translations(conn, [s.id for s in segs])
        assert trs[segs[2].id].text == "“Hôm nay cậu thế nào?” Rin hỏi."
        assert trs[segs[3].id].text == "“Tôi ổn, cảm ơn cậu,” Tomo đáp."
        assert trs[segs[3].id].human_locked is True
        view = reviewer.load_review_report(conn, vol)
        assert len(view.actions) == 2


def test_resolve_rejects_broken_placeholders_and_freezes(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    with open_db(settings.db_path) as conn, transaction(conn):
        conn.execute(
            "UPDATE segment SET source_text = ? WHERE id = ?",
            ("Rin greeted <t1>Tomo</t1> warmly.", segs[1].id),
        )
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[
                (segs[1].id, "warning", "english", "test tag guard"),
            ],
        )
    calls = 0

    def responder(_req: LLMRequest) -> str:
        nonlocal calls
        calls += 1
        return json.dumps(
            {
                "decisions": [
                    {
                        "ordinal": segs[1].ordinal,
                        "action": "fix",
                        "text": "Rin chào Tomo không có thẻ.",  # drops <t1>...</t1>
                        "reason": "thử bỏ thẻ",
                    }
                ]
            }
        )

    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    actions, rejected, rounds_run = reviewer.resolve_open_issues(
        settings.db_path, runner, "mock-model", vol, max_rounds=2
    )
    assert actions == []
    assert rejected == 1
    assert rounds_run == 1  # Lock-on-Clean stops after rejected round with no progress
    assert calls == 1


def test_audit_volume_quality_computes_weighted_otqs_and_persists(tmp_path: Path) -> None:
    settings, vol, _segs = _setup_volume(tmp_path)

    def responder(_req: LLMRequest) -> str:
        return json.dumps(
            {
                "terminology_score": 90,
                "consistency_score": 80,
                "style_score": 85,
                "note": "Bản dịch mượt, giữ đúng giọng nhân vật.",
                "highlights": ["Nhất quán tên nhân vật"],
            }
        )

    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    report = reviewer.audit_volume_quality(
        settings.db_path, runner, "mock-model", vol, score_with_llm=True
    )
    # 0.3*90 + 0.3*80 + 0.4*85 = 27 + 24 + 34 = 85
    assert report.overall_score == 85
    assert report.terminology_score == 90
    assert report.consistency_score == 80
    assert report.style_score == 85
    assert report.verdict == "ready"
    assert len(report.chapters) == 1

    loaded = services.last_review_report(settings, vol)
    assert loaded.report is not None
    assert loaded.report.overall_score == 85


def test_resolve_preserves_concurrent_notes_and_human_lock_on_dismiss(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[
                (segs[1].id, "warning", "english", "concurrent dismiss lock"),
                (segs[2].id, "warning", "pronoun", "concurrent translator note"),
            ],
        )

    def responder(req: LLMRequest) -> str:
        # Simulate user locking seg 1 and adding a translator note to seg 2 mid-flight.
        with open_db(settings.db_path) as conn, transaction(conn):
            repo.set_human_translation(conn, segment_id=segs[1].id, text="Bản sửa tay mới.")
            cur = repo.get_translations(conn, [segs[2].id])[segs[2].id]
            conn.execute(
                "UPDATE translation SET notes = ? WHERE segment_id = ?",
                (f"{cur.notes} ⟦{segs[2].ordinal}#tn|Chú thích mới⟧".strip(), segs[2].id),
            )
        return json.dumps(
            {
                "decisions": [
                    {
                        "ordinal": segs[1].ordinal,
                        "action": "dismiss",
                        "text": None,
                        "reason": "thử bỏ qua dòng vừa khóa",
                    },
                    {
                        "ordinal": segs[2].ordinal,
                        "action": "fix",
                        "text": "“Hôm nay cậu sao rồi?” Rin hỏi.",
                        "reason": "sửa đại từ giữ chú thích",
                    },
                ]
            }
        )

    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    actions, rejected, _rounds = reviewer.resolve_open_issues(
        settings.db_path, runner, "mock-model", vol, max_rounds=1
    )
    assert rejected == 0
    by_seg = {a.segment_id: a for a in actions}
    assert segs[1].id not in by_seg  # locked mid-flight, dismiss skipped
    assert by_seg[segs[2].id].action == "fix"

    with open_db(settings.db_path) as conn:
        trs = repo.get_translations(conn, [segs[1].id, segs[2].id])
        assert trs[segs[1].id].text == "Bản sửa tay mới."
        assert trs[segs[1].id].human_locked is True
        assert "Chú thích mới" in (trs[segs[2].id].notes or "")


def test_consistency_fallback_and_deterministic_audit(tmp_path: Path) -> None:
    from yomiflow.llm.errors import ProviderError

    settings, vol, segs = _setup_volume(tmp_path)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[(segs[1].id, "warning", "pronoun_flip", "Đổi xưng hô giữa chừng")],
        )

    def failing(_req: LLMRequest) -> str:
        raise ProviderError("mock failure")

    runner = LLMRunner(MockProvider(responder=failing), budget=Budget(10.0))
    findings = reviewer.review_volume_consistency(settings.db_path, runner, "mock-model", vol)
    assert len(findings) == 1
    assert findings[0].code == "pronoun_flip"

    report = reviewer.audit_volume_quality(
        settings.db_path,
        runner,
        "mock-model",
        vol,
        consistency_findings=findings,
        score_with_llm=False,
    )
    assert report.overall_score is not None and report.overall_score > 0
    assert report.chapters[0].open_issues == 1


def test_all_on_clears_review_and_cli_spends_uses_override(tmp_path: Path) -> None:
    from yomiflow import cli
    from yomiflow.config import ModelChoice

    settings = Settings(data_dir=tmp_path / "data").model_copy(
        update={
            "review": ModelChoice(provider="deepseek", model="deepseek-v4-pro"),
            "refine_mode": "editor",
        }
    )
    dry = settings.all_on("echo")
    assert dry.review is None

    # CLI _spends respects override_model and settings.refine_mode.
    assert cli._spends(settings, "review") is True
    assert cli._spends(dry, "review") is False
    local_review = settings.model_copy(update={"review": ModelChoice(provider="echo", model="e")})
    assert cli._spends(local_review, "review") is False
    # Paid --model overrides local review model.
    assert cli._spends(local_review, "review", override_model=True) is True
    # refine with default mode=None inherits settings.refine_mode="editor".
    parser = cli.build_parser()
    assert parser.parse_args(["refine", "1"]).mode is None
    assert (
        cli._spends(
            settings.model_copy(update={"translate": ModelChoice(provider="echo", model="e")}),
            "refine",
            None,
        )
        is True
    )


def test_resolve_dismiss_persists_after_qa_rerun(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[(segs[1].id, "warning", "english", "fake warning")],
        )

    def responder(_req: LLMRequest) -> str:
        return json.dumps(
            {
                "decisions": [
                    {
                        "ordinal": segs[1].ordinal,
                        "action": "dismiss",
                        "text": None,
                        "reason": "không phải lỗi",
                    }
                ]
            }
        )

    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    actions, rejected, _ = reviewer.resolve_open_issues(
        settings.db_path, runner, "mock-model", vol, max_rounds=2
    )
    assert rejected == 0
    assert len(actions) == 1 and actions[0].action == "dismiss"
    with open_db(settings.db_path) as conn:
        still = [i for i in repo.list_qa_issues(conn, volume_id=vol) if i.segment_id == segs[1].id]
        assert still == []


def test_audit_volume_quality_scopes_edges_to_samples(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    # Build >12 segments so "Mika" sits outside the sampled indices.
    filler = "".join(f"<p>Line {i} with plain narration only.</p>" for i in range(1, 20))
    body = "<h1>Chapter One</h1>" + filler[:80] + "<p>Mika walked past quietly.</p>" + filler[80:]
    epub = build_epub(tmp_path / "big.epub", [Chapter("ch01.xhtml", "Chapter One", body)])
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="ScopeSeries")
        series_id = repo.get_volume(conn, vol).series_id
        bible = load_bible(conn, series_id)
        bible.characters = [
            Character(id="rin", code="rn", name="Rin", gender="female"),
            Character(id="mika", code="mk", name="Mika", gender="female"),
        ]
        bible.edges = [
            Edge(src="mika", dst="rin", self_term="em", other_term="chị", status="confirmed")
        ]
        save_bible(conn, series_id, bible)
        segs = repo.list_segments(conn, volume_id=vol)
        for s in segs:
            repo.write_machine_translation(
                conn,
                segment_id=s.id,
                text=f"VI {s.ordinal}",
                origin="llm",
                model="m",
                cache_key=None,
            )
    seen_prompts: list[str] = []

    def responder(req: LLMRequest) -> str:
        seen_prompts.append(req.messages[-1].content)
        return json.dumps(
            {
                "terminology_score": 8,
                "consistency_score": 8,
                "style_score": 8,
                "note": "ok",
                "highlights": [],
            }
        )

    # Confirm Mika is not in the sampled lines; edges must not include mk→rn.
    with open_db(settings.db_path) as conn:
        ch_segs = repo.list_segments(conn, volume_id=vol)
        trs = repo.get_translations(conn, [s.id for s in ch_segs])
        sampled = reviewer._pick_samples(ch_segs, trs)
    assert all("Mika" not in src for _, src, _ in sampled)
    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    reviewer.audit_volume_quality(settings.db_path, runner, "mock-model", vol)
    assert len(seen_prompts) == 1
    assert "mk→rn" not in seen_prompts[0]
