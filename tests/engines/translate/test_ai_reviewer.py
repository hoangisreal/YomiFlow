"""Tests for autonomous AI review, Lock-on-Clean Auto-Resolve, and MAS-LitEval audit (ADR-0023)."""

from __future__ import annotations

import json
import re
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, Edge
from yomiflow.engines.qa import checks as qa_checks
from yomiflow.engines.qa import line_checks
from yomiflow.engines.translate import audit, reviewer
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import monitor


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
        view = audit.load_review_report(conn, vol)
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
    report = audit.audit_volume_quality(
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


def test_a_note_written_while_a_fix_is_checked_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    line = segs[2]
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn, volume_id=vol, issues=[(line.id, "warning", "pronoun", "sai xưng hô")]
        )
    real = line_checks.regressions

    def checked(*args: Any, **kwargs: Any) -> list[str]:
        with open_db(settings.db_path) as conn:
            notes = repo.get_translations(conn, [line.id])[line.id].notes
            repo.set_translation_notes(
                conn, segment_id=line.id, notes=f"{notes} ⟦{line.ordinal}#tn|Chú thích mới⟧"
            )
        return real(*args, **kwargs)

    monkeypatch.setattr(line_checks, "regressions", checked)
    decision = {"ordinal": line.ordinal, "action": "fix", "text": "“Hôm nay cậu sao rồi?” Rin hỏi."}
    mock = MockProvider(responder=lambda _r: json.dumps({"decisions": [decision]}))
    [done], _, _ = reviewer.resolve_open_issues(
        settings.db_path, LLMRunner(mock, budget=Budget(None)), "m", vol, max_rounds=1
    )
    assert done.action == "fix"
    with open_db(settings.db_path) as conn:
        assert "Chú thích mới" in repo.get_translations(conn, [line.id])[line.id].notes


def test_consistency_fallback_and_deterministic_audit(tmp_path: Path) -> None:
    from yomiflow.infra.llm.errors import ProviderError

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

    report = audit.audit_volume_quality(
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
    from yomiflow.interfaces import cli
    from yomiflow.usecases.config import ModelChoice

    settings = Settings(data_dir=tmp_path / "data").model_copy(
        update={
            "review": ModelChoice(provider="deepseek", model="deepseek-v4-pro"),
            "refine_mode": "editor",
        }
    )
    dry = settings.all_on("echo")
    assert dry.review is None

    # CLI _spends respects override_model and settings.refine_mode.
    assert cli.spending._spends(settings, "review") is True
    assert cli.spending._spends(dry, "review") is False
    local_review = settings.model_copy(update={"review": ModelChoice(provider="echo", model="e")})
    assert cli.spending._spends(local_review, "review") is False
    # Paid --model overrides local review model.
    assert cli.spending._spends(local_review, "review", override_model=True) is True
    # refine with default mode=None inherits settings.refine_mode="editor".
    parser = cli.build_parser()
    assert parser.parse_args(["refine", "1"]).mode is None
    assert (
        cli.spending._spends(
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
        sampled = audit._pick_samples(ch_segs, trs)
    assert all("Mika" not in src for _, src, _ in sampled)
    runner = LLMRunner(MockProvider(responder=responder), budget=Budget(10.0))
    audit.audit_volume_quality(settings.db_path, runner, "mock-model", vol)
    assert len(seen_prompts) == 1
    assert "mk→rn" not in seen_prompts[0]


def _seed_fix(settings: Settings, vol: int, seg: repo.SegmentRow, notes: str) -> None:
    with open_db(settings.db_path) as conn, transaction(conn):
        conn.execute("UPDATE translation SET notes = ? WHERE segment_id = ?", (notes, seg.id))
        repo.replace_qa_issues(
            conn, volume_id=vol, issues=[(seg.id, "warning", "pronoun", "dùng tôi thay vì tớ")]
        )


def _resolve_with(
    settings: Settings, vol: int, ordinal: int, text: str
) -> tuple[list[reviewer.ResolvedAction], int]:
    reply = {"decisions": [{"ordinal": ordinal, "action": "fix", "text": text, "reason": "x"}]}
    runner = LLMRunner(MockProvider(responder=lambda _r: json.dumps(reply)), budget=Budget(10.0))
    actions, rejected, _rounds = reviewer.resolve_open_issues(
        settings.db_path, runner, "mock-model", vol, max_rounds=1
    )
    return actions, rejected


def test_a_terse_line_may_be_corrected_but_not_cut(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    said = "I really do not think that we should be going into that old house at this hour"
    book = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", f"<p>“{said},” Rin said.</p>")])
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, book, books_dir=settings.books_dir, series="S")
        line = repo.list_segments(conn, volume_id=vol)[-1]
        with transaction(conn):
            repo.write_machine_translation(
                conn,
                segment_id=line.id,
                text="“Tôi không vào đó đâu,” Rin nói.",
                origin="llm",
                model="m",
                cache_key=None,
                notes="",
            )
    _seed_fix(settings, vol, line, "")
    assert _resolve_with(settings, vol, line.ordinal, "“Tớ không,” Rin nói.") == ([], 1)
    [done], rejected = _resolve_with(settings, vol, line.ordinal, "“Tớ không vào đó đâu,” Rin nói.")
    assert (done.after, rejected) == ("“Tớ không vào đó đâu,” Rin nói.", 0)


def test_a_fix_refused_by_qa_gives_the_reason_a_bug_report_knows(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    _seed_fix(settings, vol, segs[2], "")
    assert _resolve_with(settings, vol, segs[2].ordinal, "Hôm nay cậu thế nào? Rin hỏi tớ.") == (
        [],
        1,
    )
    with open_db(settings.db_path) as conn:
        [(error,)] = conn.execute("SELECT error FROM translation_attempt WHERE valid = 0")
    assert monitor._refusal(error) == "QA kém hơn bản nháp"


def _exported(settings: Settings, vol: int, out: Path) -> str:
    with open_db(settings.db_path) as conn:
        export_volume(conn, vol, out, books_dir=settings.books_dir, run_epubcheck=False)
    with zipfile.ZipFile(out) as z:
        return "".join(z.read(n).decode() for n in z.namelist() if n.endswith((".xhtml", ".ncx")))


@pytest.mark.parametrize(
    "reply",
    [
        "“Hôm nay cậu thế nào?” Rin hỏi. ⟦2#1|Rn>Tm⟧ ⟦2#tn|Chú thích bí mật⟧",
        "[{n}] “Hôm nay cậu thế nào?” ⟦2#1|Tm>Rn⟧ Rin hỏi.",
        "“Hôm nay cậu thế nào?”\nRin hỏi.\n⟦2#1|Rn>Tm⟧",
        "“Hôm nay cậu thế nào?” Rin hỏi. ⟦2#1|Rn>Tm",
        "“Hôm nay cậu thế nào?” Rin hỏi. ⟦2#tn|chưa đóng\n“nửa sau”",
    ],
)
def test_resolve_keeps_note_codes_out_of_the_book(tmp_path: Path, reply: str) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    seg = segs[2]
    notes = f"⟦{seg.ordinal}#1|Rn>Tm⟧ ⟦{seg.ordinal}#tn|Chú thích bí mật⟧"
    _seed_fix(settings, vol, seg, notes)
    actions, rejected = _resolve_with(
        settings, vol, seg.ordinal, reply.replace("{n}", str(seg.ordinal))
    )
    assert rejected == 0
    clean = "“Hôm nay cậu thế nào?” Rin hỏi."
    assert [a.after for a in actions] == [clean]
    with open_db(settings.db_path) as conn:
        tr = repo.get_translations(conn, [seg.id])[seg.id]
    assert (tr.text, tr.base_text) == (clean, clean)
    assert tr.notes == notes  # who speaks to whom and the translator's note are kept as stored
    book = _exported(settings, vol, tmp_path / "vi.epub")
    assert clean in book
    assert "⟦" not in book and "bí mật" not in book


def test_resolve_rejects_an_answer_that_is_only_note_codes(tmp_path: Path) -> None:
    settings, vol, segs = _setup_volume(tmp_path)
    seg = segs[2]
    _seed_fix(settings, vol, seg, f"⟦{seg.ordinal}#1|Rn>Tm⟧")
    actions, rejected = _resolve_with(settings, vol, seg.ordinal, f"⟦{seg.ordinal}#1|Rn>Tm⟧")
    assert (actions, rejected) == ([], 1)
    with open_db(settings.db_path) as conn:
        assert repo.get_translations(conn, [seg.id])[seg.id].text.endswith("Rin hỏi tôi.")


def test_codes_already_stored_in_the_text_are_flagged_and_never_exported(tmp_path: Path) -> None:
    """v0.1.3 stored them: the library stays as it is, the book must be clean."""
    settings, vol, segs = _setup_volume(tmp_path)
    leaked = "“Hôm nay cậu thế nào?” Rin hỏi. ⟦2#1|Rn>Tm⟧ ⟦2#tn|Bí mật⟧"
    with open_db(settings.db_path) as conn, transaction(conn):
        for seg, text in (
            (segs[0], "Chương Một ⟦0#tn|Bí mật⟧"),  # a heading also feeds the contents page
            (segs[1], "Rin chào Tomo ⟦niềm nở⟧."),  # brackets that are not a code stay
            (segs[2], leaked),
        ):
            conn.execute("UPDATE translation SET text = ? WHERE segment_id = ?", (text, seg.id))
        # A line approved by hand with the code still in it.
        conn.execute(
            "UPDATE translation SET text = text || ' ⟦3#1|Tm>Rn⟧' WHERE segment_id = ?",
            (segs[3].id,),
        )
    with open_db(settings.db_path) as conn:
        issues = qa_checks.run_qa(conn, vol)
    flagged = {i.segment_id for i in issues if i.code == line_checks.LEAKED_NOTE}
    assert flagged == {segs[0].id, segs[2].id, segs[3].id}
    book = _exported(settings, vol, tmp_path / "vi.epub")
    assert "“Hôm nay cậu thế nào?” Rin hỏi.</p>" in book
    assert "Rin chào Tomo ⟦niềm nở⟧." in book
    assert "Tomo đáp.</p>" in book
    assert re.findall(r"⟦[^⟧]*⟧?", book) == ["⟦niềm nở⟧"]
    assert "Bí mật" not in book
    with open_db(settings.db_path) as conn:
        assert repo.get_translations(conn, [segs[2].id])[segs[2].id].text == leaked


def test_auto_review_redo_pass_targets_remaining_issues_and_marks_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.usecases.services import review as review_mod

    settings, vol, segs = _setup_volume(tmp_path)
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn,
            volume_id=vol,
            issues=[
                (segs[0].id, "warning", "override", "bỏ qua khi tự sửa"),
                (segs[1].id, "warning", "english", "còn tiếng Anh"),
                (segs[2].id, "warning", "pronoun", "xưng hô sai"),
                (segs[3].id, "warning", "pronoun", "dòng khóa tay"),
            ],
        )
    rounds: list[int] = []
    redo_ids: set[int] = set()
    audit_kwargs: dict[str, Any] = {}

    def fake_resolve(
        _db: object, _runner: object, _model: str, volume_id: int, **kw: Any
    ) -> tuple[list[reviewer.ResolvedAction], int, int]:
        rounds.append(int(kw["max_rounds"]))
        if len(rounds) == 1:
            with open_db(settings.db_path) as conn:
                for issue in repo.list_qa_issues(conn, volume_id=volume_id):
                    if issue.segment_id == segs[1].id:
                        repo.resolve_qa_issue(conn, issue.id)
        return [], 0, 1

    def fake_redo(_settings: object, _volume: int, ids: list[int], **_kw: Any) -> RunStats:
        redo_ids.update(ids)
        with open_db(settings.db_path) as conn:
            repo.write_machine_translation(
                conn,
                segment_id=segs[2].id,
                text="Bản mới.",
                origin="llm",
                model="m",
                cache_key=None,
            )
        return RunStats(segments_sent=1, segments_written=1, skipped_locked=1)

    def fake_audit(
        _db: object, _runner: object, model: str, volume_id: int, **kw: Any
    ) -> audit.AuditReport:
        audit_kwargs.update(kw)
        return audit.AuditReport(
            volume_id=volume_id,
            model=model,
            ran_at="2026-12-23T00:00:00+00:00",
            overall_score=90,
            terminology_score=90,
            consistency_score=90,
            style_score=90,
            verdict="ready",
            rounds_run=int(kw["rounds_run"]),
            auto_cycle=bool(kw["auto_cycle"]),
            redo_rounds=int(kw["redo_rounds"]),
            redo_written=int(kw["redo_written"]),
            open_issues=0,
        )

    runner = LLMRunner(MockProvider(responder=lambda _r: "{}"), budget=Budget(10.0))
    monkeypatch.setattr(review_mod, "make_runner", lambda *_a, **_k: runner)
    monkeypatch.setattr(review_mod, "redo_segments", fake_redo)
    monkeypatch.setattr(reviewer, "resolve_open_issues", fake_resolve)
    monkeypatch.setattr(reviewer, "review_volume_consistency", lambda *_a, **_k: [])
    monkeypatch.setattr(audit, "audit_volume_quality", fake_audit)
    report = review_mod.auto_review(
        settings,
        vol,
        run_editor=False,
        resolve_issues=True,
        check_consistency=True,
        score_audit=True,
        max_rounds=2,
        redo_rounds=1,
        auto_cycle=True,
    )
    assert rounds == [2, 1]
    assert redo_ids == {segs[2].id, segs[3].id}  # skip code and the resolved line stay out
    assert audit_kwargs["auto_cycle"] is True
    assert audit_kwargs["redo_rounds"] == 1 and audit_kwargs["redo_written"] == 1
    assert audit_kwargs["rounds_run"] == 2
    assert report.auto_cycle is True and report.redo_written == 1
    assert report.redo_rounds == 1


def test_the_review_after_a_redo_pass_counts_what_the_redo_spent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The redo had a budget of its own, so the audit after it could go past the volume's cap."""
    from yomiflow.engines.translate.engine import Translator
    from yomiflow.engines.translate.state import RunStats
    from yomiflow.infra.llm.errors import BudgetExceededError
    from yomiflow.usecases.services import review as review_mod
    from yomiflow.usecases.services import translation as translation_mod

    settings, vol, segs = _setup_volume(tmp_path)
    settings = settings.model_copy(update={"budget_usd": 5.0})
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.replace_qa_issues(
            conn, volume_id=vol, issues=[(segs[2].id, "warning", "pronoun", "xưng hô sai")]
        )

    def runner(
        _choice: object, _settings: object, _volume: object, budget: Budget, *_a: Any, **_k: Any
    ) -> LLMRunner:
        return LLMRunner(MockProvider(responder=lambda _r: "{}"), budget=budget)

    def costly_redo(self: Translator, *_a: Any, **_k: Any) -> RunStats:
        self.route_state().budget.spent_usd += 4.0
        return RunStats(segments_written=1)

    def too_dear(_db: object, runner: LLMRunner, *_a: Any, **_k: Any) -> audit.AuditReport:
        runner.budget.reserve(2.0)
        raise AssertionError("4 + 2 USD passed a cap of 5")

    monkeypatch.setattr(review_mod, "make_runner", runner)
    monkeypatch.setattr(translation_mod, "make_runner", runner)
    monkeypatch.setattr(Translator, "fix_lines", costly_redo)
    monkeypatch.setattr(reviewer, "resolve_open_issues", lambda *_a, **_k: ([], 0, 1))
    monkeypatch.setattr(audit, "audit_volume_quality", too_dear)
    with pytest.raises(BudgetExceededError):
        review_mod.auto_review(
            settings, vol, run_editor=False, check_consistency=False, redo_rounds=1
        )


def test_auto_cycle_current_needs_an_auto_audit_newer_than_the_text(tmp_path: Path) -> None:
    from yomiflow.usecases.services import review as review_mod

    settings, vol, _segs = _setup_volume(tmp_path)
    assert not review_mod.auto_cycle_current(settings, vol)

    def record(**changes: Any) -> None:
        report = audit.AuditReport(
            volume_id=vol,
            model="mock-model",
            ran_at="2999-01-01T00:00:00+00:00",
            overall_score=90,
            terminology_score=90,
            consistency_score=90,
            style_score=90,
            verdict="ready",
            auto_cycle=True,
        ).model_copy(update=changes)
        with open_db(settings.db_path) as conn, transaction(conn):
            repo.add_event(
                conn,
                volume_id=vol,
                kind=audit.AUDIT_EVENT,
                payload=report.model_dump(),
            )

    record()
    assert review_mod.auto_cycle_current(settings, vol)
    record(auto_cycle=False)
    assert not review_mod.auto_cycle_current(settings, vol)
    record(ran_at="2000-01-01T00:00:00+00:00")
    assert not review_mod.auto_cycle_current(settings, vol)


# ---------------------------------------------------------------- several scenes at once
def _flagged_book(tmp_path: Path, chapters: int = 8) -> tuple[Settings, int]:
    """One line with a wrong pronoun in each chapter."""
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(
        tmp_path / "book.epub",
        [
            Chapter(f"c{n}.xhtml", f"C{n}", f"<p>“How are you, number {n}?” Rin asked Tomo.</p>")
            for n in range(1, chapters + 1)
        ],
    )
    with open_db(settings.db_path) as conn:
        vol = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        rin = Character(id="rin", code="Rn", name="Rin")
        tomo = Character(id="tomo", code="Tm", name="Tomo")
        edge = Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")
        save_bible(conn, 1, Bible(series="S", characters=[rin, tomo], edges=[edge]))
        for seg in repo.list_segments(conn, volume_id=vol):
            repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text="“Mày thế nào?” Rin hỏi Tomo.",
                origin="llm",
                model="m",
                cache_key=None,
                notes=f"⟦{seg.ordinal}#1|Rn>Tm⟧",
            )
        qa_checks.run_qa(conn, vol)
    return settings, vol


def _review_reply(request: LLMRequest) -> str:
    text = request.messages[-1].content
    if "Mẫu trích đoạn" in text:
        return json.dumps(
            {"terminology_score": 90, "consistency_score": 90, "style_score": 90, "note": "ok"}
        )
    if "CẦN XỬ LÝ" in text:
        fix = {"ordinal": 1, "action": "fix", "text": "“Cậu thế nào?” Rin hỏi Tomo.", "reason": "x"}
        return json.dumps({"decisions": [fix]})
    return "[1] “Cậu thế nào?” Rin hỏi Tomo."


Step = Literal["resolve", "score", "pronouns"]


def _run_step(
    step: Step,
    settings: Settings,
    vol: int,
    answer: Callable[[LLMRequest], str],
    concurrency: int,
    cancel: threading.Event | None = None,
) -> tuple[int, object]:
    """(requests sent, what the step found or wrote)"""
    mock = MockProvider(responder=answer)
    runner = LLMRunner(mock)
    db = settings.db_path
    result: object
    try:
        if step == "resolve":
            actions, _, _ = reviewer.resolve_open_issues(
                db, runner, "m", vol, max_rounds=1, concurrency=concurrency, cancel=cancel
            )
            result = [(a.segment_id, a.action, a.after) for a in actions]
        elif step == "score":
            report = audit.audit_volume_quality(
                db, runner, "m", vol, concurrency=concurrency, cancel=cancel
            )
            result = [(c.ordinal, c.overall_score, c.note) for c in report.chapters]
        else:
            with open_db(db) as conn:
                open_issues = repo.list_qa_issues(conn, volume_id=vol)
            wrong = {i.segment_id: [i.message] for i in open_issues if i.segment_id is not None}
            fixer = Translator(db, runner=runner, model="m", concurrency=concurrency, cancel=cancel)
            fixer.fix_pronouns(vol, wrong, standalone=True)
            result = fixer.answered
    except Cancelled:
        result = "cancelled"
    return len(mock.calls), result


@pytest.mark.parametrize("step", ["resolve", "score", "pronouns"])
def test_review_steps_ask_about_several_scenes_at_once(tmp_path: Path, step: Step) -> None:
    settings, vol = _flagged_book(tmp_path)
    count, together = threading.Condition(), threading.Event()
    calls = waiting = 0

    def answer(request: LLMRequest) -> str:
        nonlocal calls, waiting
        with count:
            calls += 1
            waiting += 1
            if waiting == 3:
                together.set()
        # The first may be sent alone, for the vendor's cache.
        assert calls == 1 or together.wait(10), "the scenes wait for each other"
        with count:
            waiting -= 1
        return _review_reply(request)

    sent, found = _run_step(step, settings, vol, answer, concurrency=3)
    assert sent == 8
    one_by_one, same_vol = _flagged_book(tmp_path / "serial")
    assert _run_step(step, one_by_one, same_vol, _review_reply, concurrency=1) == (8, found)


@pytest.mark.parametrize("step", ["resolve", "score", "pronouns"])
def test_a_stop_keeps_the_answers_on_their_way(tmp_path: Path, step: Step) -> None:
    settings, vol = _flagged_book(tmp_path)
    cancel = threading.Event()
    lock = threading.Lock()
    calls = 0

    def answer(request: LLMRequest) -> str:
        nonlocal calls
        with lock:
            calls += 1
            if calls == 3:
                cancel.set()
        return _review_reply(request)

    sent, found = _run_step(step, settings, vol, answer, concurrency=3, cancel=cancel)
    assert 3 <= sent <= 5 and found == "cancelled"
    with open_db(settings.db_path) as conn:
        qa_checks.run_qa(conn, vol)  # as the services do after a stop
    again, _ = _run_step(step, settings, vol, _review_reply, concurrency=3)
    assert sent + again == 8


def test_nothing_is_asked_after_a_stop_that_came_while_an_answer_was_written(
    tmp_path: Path,
) -> None:
    settings, vol = _flagged_book(tmp_path)
    cancel = threading.Event()
    mock = MockProvider(responder=_review_reply)

    def save() -> None:  # the other scenes wait here for their turn
        if len(mock.calls) >= 2 and not cancel.is_set():
            time.sleep(0.3)
            cancel.set()
            sent.append(len(mock.calls))

    sent: list[int] = []
    with pytest.raises(Cancelled):
        reviewer.resolve_open_issues(
            settings.db_path, LLMRunner(mock), "m", vol, concurrency=3, cancel=cancel, save=save
        )
    assert len(mock.calls) == sent[0]
