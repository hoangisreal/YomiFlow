"""Learning from a Vietnamese translation the user supplies (ADR-0017): alignment, upload
checks, the paid extraction into the notebook, style examples and the translate prompt.

Every book and "translation" here is generated (tests/support/ref_builder.py); models are mocked."""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from functools import partial
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.llm_fakes import InterruptedWait
from support.ref_builder import make_chapters, write_en, write_vi

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.merge import merge_bibles
from yomiflow.content.bible.model import (
    REFERENCE,
    Bible,
    Character,
    Edge,
    GlossaryEntry,
    StyleExample,
)
from yomiflow.content.formats.errors import FormatError
from yomiflow.engines.align import aligner, learn
from yomiflow.engines.align.aligner import align_chapters, align_paragraphs
from yomiflow.engines.align.reader import read_reference
from yomiflow.engines.align.store import load_alignment, reference_path
from yomiflow.engines.translate.prompt import STYLE_EXAMPLES_HEADING, system_prompt
from yomiflow.infra.llm.errors import BudgetExceededError, FatalProviderError, ProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.infra.system import filelock
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.shared.errors import Cancelled, code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import ModelChoice, Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.library.reimport import reimport_volume


# ------------------------------------------------------------------ aligner
def test_paragraphs_pair_one_to_one_and_find_merges_and_splits() -> None:
    ch = make_chapters(1, chapters=1)[0]
    en, vi = [p.en for p in ch], [p.vi for p in ch]
    beads = align_paragraphs(en, vi)
    assert [(b.en, b.vi) for b in beads] == [((i,), (i,)) for i in range(len(en))]
    assert sum(b.score >= 0.5 for b in beads) >= 0.8 * len(beads)
    assert align_paragraphs(en, vi) == beads  # deterministic

    merged = [vi[0] + " " + vi[1], *vi[2:]]
    assert (align_paragraphs(en, merged)[0].en, align_paragraphs(en, merged)[0].vi) == (
        (0, 1),
        (0,),
    )
    split_at = len(vi[3]) // 2
    split = [*vi[:3], vi[3][:split_at], vi[3][split_at:], *vi[4:]]
    beads = align_paragraphs(en, split)
    assert any(b.en == (3,) and b.vi == (3, 4) for b in beads)


def test_unpaired_paragraphs_and_empty_sides() -> None:
    assert align_paragraphs(["One line."], []) == [
        type(align_paragraphs(["One line."], [])[0])((0,), (), 0.0)
    ]
    ch = make_chapters(2, chapters=1)[0]
    en = [p.en for p in ch]
    vi = [p.vi for p in ch]
    vi.insert(
        5, "Chú thích của người dịch: phần này rất dài và không có trong bản gốc tiếng Anh. " * 3
    )
    beads = align_paragraphs(en, vi)
    assert any(b.en == () and b.vi == (5,) for b in beads)
    assert all(b.score == 0.0 for b in beads if not b.en or not b.vi)


def test_chapters_skip_a_translators_page_and_a_missing_chapter() -> None:
    book = make_chapters(3, chapters=4)
    en = [(f"Chapter {k}", [p.en for p in ch]) for k, ch in enumerate(book, start=1)]
    vi = [("Lời người dịch", ["Bản dịch làm vì yêu thích, đọc vui nhé các bạn."])]
    vi += [(f"Chương {k}", [p.vi for p in ch]) for k, ch in enumerate(book, start=1) if k != 3]
    pairs = [(p.en, p.vi) for p in align_chapters(en, vi)]
    assert pairs == [(None, 0), (0, 1), (1, 2), (2, None), (3, 3)]


def test_japanese_alignment_uses_japanese_length_ratio() -> None:
    ja = [
        "これは｜秘密《ひみつ》の物語の始まりだった。" * 2,
        "「おはよう、トモ先輩。今日はいい天気ですね。」" * 2,
        "小さな町の朝はいつも静かで、鳥の声だけが響いていた。" * 2,
    ]
    # ~4.1 Vietnamese chars per Japanese base char (past the English 3.0 clamp).
    vi = [
        "Đây là khởi đầu của một câu chuyện bí mật, dài lắm rồi. " * 2,
        "“Chào buổi sáng, tiền bối Tomo. Hôm nay trời đẹp và dịu quá.” " * 2,
        "Buổi sáng ở thị trấn nhỏ thật yên tĩnh, chỉ có tiếng chim hót vang khắp nơi. " * 2,
    ]
    en_ch = [("第一章", ja)]
    vi_ch = [("Chương 1", vi)]
    assert align_chapters(en_ch, vi_ch, lang="ja") == [
        type(align_chapters(en_ch, vi_ch, lang="ja")[0])(0, 0)
    ]
    beads = align_paragraphs(ja, vi, lang="ja")
    assert [(b.en, b.vi) for b in beads] == [((0,), (0,)), ((1,), (1,)), ((2,), (2,))]
    assert all(b.score >= 0.5 for b in beads)
    # Without lang="ja" the 3.0 English ratio clamp ruins confidence on Japanese text.
    assert any(b.score < 0.5 for b in align_paragraphs(ja, vi, lang="en"))


# ------------------------------------------------------------------ fixtures
def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data").all_on("echo")


def _volume(tmp_path: Path, seed: int = 7) -> tuple[Settings, int]:
    settings = _settings(tmp_path)
    settings.ensure_dirs()
    epub = write_en(tmp_path / "en.epub", make_chapters(seed))
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Invented")
    return settings, vid


def _vi_file(tmp_path: Path, seed: int = 7, **kw: bool | int) -> Path:
    return write_vi(tmp_path / f"vi-{seed}.epub", make_chapters(seed), **kw)  # type: ignore[arg-type]


# ------------------------------------------------------------------ reading and adding
def test_add_aligns_and_keeps_the_file_local(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    view = services.add_reference(settings, vid, _vi_file(tmp_path, front_page=True, drop=2))
    assert view.stats.chapters_en == 3 and view.stats.chapters_matched == 2
    assert view.stats.share >= 0.5 and not view.stale
    assert view.learn_calls >= 1 and view.learn_usd is None  # echo has no price
    assert view.learn_quota is None
    codex = settings.model_copy(update={"prescan_map": ModelChoice.parse("codex-cli:gpt-5.5")})
    on_plan = services.reference_view(codex, vid)
    assert on_plan is not None and on_plan.learn_quota == "codex-cli:gpt-5.5"
    assert on_plan.learn_usd is None
    saved = load_alignment(settings.data_dir, vid)
    assert saved is not None and reference_path(settings.data_dir, vid).is_file()
    assert [c.en_ordinal for c in saved.chapters] == [1, 2, 3]
    assert saved.chapters[1].vi_paragraphs == []  # the dropped chapter: nothing stored
    assert services.reference_view(settings, vid) is not None
    assert services.remove_reference(settings, vid)
    assert services.reference_view(settings, vid) is None


def test_a_translation_of_another_volume_is_refused(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    with pytest.raises(services.ReferenceMismatchError) as err:
        services.add_reference(settings, vid, _vi_file(tmp_path, seed=99))
    assert code_of(err.value) is not None and code_of(err.value)[0] == "reference_mismatch"  # type: ignore[index]
    assert load_alignment(settings.data_dir, vid) is None


def test_upload_checks_format_language_and_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.4 nothing")
    with pytest.raises(FormatError):
        read_reference(pdf)
    english = write_en(tmp_path / "en-again.epub", make_chapters(7))
    with pytest.raises(FormatError) as err:
        read_reference(english)
    assert code_of(err.value) == ("reference_not_vietnamese", {})
    monkeypatch.setattr("yomiflow.engines.align.reader.MAX_REFERENCE_BYTES", 100)
    with pytest.raises(FormatError) as err:
        read_reference(_vi_file(tmp_path))
    assert code_of(err.value) is not None and code_of(err.value)[0] == "reference_too_large"  # type: ignore[index]


def test_a_txt_translation_is_read(tmp_path: Path) -> None:
    book = make_chapters(7)
    text = "\n\n".join(
        f"Chương {k}\n\n" + "\n\n".join(p.vi for p in ch) for k, ch in enumerate(book, start=1)
    )
    txt = tmp_path / "ban-dich.txt"
    txt.write_text(text, encoding="utf-8")
    chapters = read_reference(txt)
    # The heading is a paragraph, as in the English volume.
    assert len(chapters) == 3 and chapters[0].paragraphs[:2] == ["Chương 1", book[0][0].vi]


# ------------------------------------------------------------------ learning (paid, mocked)
def _reply(request: LLMRequest) -> str:
    """Answers from the batch itself, plus one invented entry that must be dropped."""
    assert request.messages[0].content.startswith(learn.LEARN_HEADER)
    user = request.messages[1].content
    out: dict[str, list[dict[str, object]]] = {"names": [], "terms": [], "address": []}
    if "Rin" in user:
        out["names"].append({"en": "Rin", "vi": "Rin", "pair": None, "evidence": ""})
    for line in user.splitlines():
        if line.endswith("Rin nói.") and "Tớ nghĩ" in line:
            k = int(line[1 : line.index("]")])
            quote = line.split("VI: ", 1)[1][:40]
            out["address"].append(
                {
                    "speaker": "Rin",
                    "listener": "Tomo",
                    "self": "tớ",
                    "other": "cậu",
                    "pair": k,
                    "evidence": quote,
                }
            )
            break
    out["address"].append(  # invented: its quote is nowhere in the text
        {
            "speaker": "Kaede",
            "listener": "Rin",
            "self": "em",
            "other": "chị",
            "pair": 1,
            "evidence": "Em xin lỗi chị nhiều lắm",
        }
    )
    out["terms"] += [
        {"en": "Old Street", "vi": "phố", "evidence": ""},
        {"en": "Moon Gate", "vi": "Cổng Trăng", "evidence": "Cổng Trăng"},  # not in the text
    ]
    return json.dumps(out, ensure_ascii=False)


def _mock_runner(
    monkeypatch: pytest.MonkeyPatch, provider: MockProvider, model: str = "mock"
) -> None:
    def runner(
        choice: ModelChoice,
        settings: Settings,
        vid: int | None,
        budget: Budget,
        *_a: object,
        **_k: object,
    ) -> LLMRunner:
        return LLMRunner(provider, budget=budget)

    monkeypatch.setattr(services.reference, "make_runner", runner)


def test_learning_adds_pending_entries_with_evidence_and_keeps_user_choices(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    with open_db(settings.db_path) as conn:
        series = repo.get_volume(conn, vid).series_id
        save_bible(
            conn,
            series,
            Bible(
                series="Invented",
                characters=[
                    Character(id="tomo", name="Tomo", name_vi="Tô Mô", status="confirmed"),
                    Character(id="rin", name="Rin", name_vi="Rinne"),  # a Phase 1 guess
                ],
                edges=[
                    Edge(
                        src="rin",
                        dst="tomo",
                        self_term="tôi",
                        other_term="bạn",
                        status="confirmed",
                        terms_from="user",
                    )
                ],
            ),
        )
    provider = MockProvider(responder=_reply)
    _mock_runner(monkeypatch, provider)
    result = services.learn_from_reference(settings, vid)
    assert provider.calls and result.batches == len(provider.calls) and not result.dry_run
    assert result.dropped >= 1  # the invented Kaede → Rin line
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, series)
        event = repo.latest_event(conn, volume_id=vid, kind=services.REFERENCE_EVENT)
    rin = bible.by_id("rin")
    assert rin is not None and rin.name_vi == "Rin" and rin.origin == REFERENCE
    assert rin.status == "proposed"
    tomo = bible.by_id("tomo")
    assert tomo is not None and tomo.name_vi == "Tô Mô"  # the user's choice stays
    # The reviewed edge is untouched; the translation's words wait as a proposal with evidence.
    edge = bible.effective_edge("rin", "tomo", (1, 1, 1))
    assert edge is not None and (edge.self_term, edge.other_term) == ("tôi", "bạn")
    proposal = next(p for p in bible.proposals if p.src == "rin")
    assert (proposal.self_term, proposal.other_term, proposal.status) == ("tớ", "cậu", "proposed")
    assert proposal.evidence and proposal.terms_from == REFERENCE
    assert any("Rin" in line and "tớ/cậu" in line for line in result.kept)
    assert bible.by_name("Kaede") is None
    term = next(g for g in bible.glossary if g.source == "Old Street")
    assert term.status == "proposed" and term.origin == REFERENCE and term.target == "phố"
    assert all(g.source != "Moon Gate" for g in bible.glossary)
    assert event is not None and event["version"] == learn.LEARN_VERSION


def test_a_japanese_source_is_not_called_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    with open_db(settings.db_path) as conn:
        repo.set_source_lang(conn, vid, "ja")
    mock = MockProvider(responder=lambda _r: '{"names": [], "terms": [], "address": []}')
    _mock_runner(monkeypatch, mock)
    services.learn_from_reference(settings, vid)
    system, user = (m.content for m in mock.calls[0].messages)
    assert system.startswith(learn.LEARN_HEADER) and "in the original Japanese" in system
    assert "English" not in system and "[1] JA: " in user and "EN: " not in user
    with open_db(settings.db_path) as conn:
        event = repo.latest_event(conn, volume_id=vid, kind=services.REFERENCE_EVENT)
    assert event is not None and event["version"] == learn.LEARN_VERSION_JA


def test_learned_words_fill_a_new_pair_and_survive_a_phase1_rerun() -> None:
    bible = Bible(series="S", characters=[Character(id="rin", name="Rin")])
    tally = learn.Tally()
    batch = [learn.PairText(1, "“Wait, Tomo,” Rin said.", "“Tớ chờ cậu à, Tomo,” Rin nói.")]
    tally.add(
        learn.LearnReply.model_validate(
            {
                "names": [{"en": "Tomo", "vi": "Tomo"}],
                "address": [
                    {
                        "speaker": "Rin",
                        "listener": "Tomo",
                        "self": "tớ",
                        "other": "cậu",
                        "pair": 1,
                        "evidence": "Tớ chờ cậu à, Tomo",
                    }
                ],
            }
        ),
        batch,
    )
    report = learn.merge_learned(bible, tally, volume=1)
    assert report.added == 2  # Tomo and the pair
    tomo = bible.by_name("Tomo")
    assert tomo is not None
    edge = bible.effective_edge("rin", tomo.id, (1, 1, 1))
    assert edge is not None and edge.terms_from == REFERENCE and edge.status == "proposed"
    assert edge.source_volume == 1 and edge.evidence == ["Tớ chờ cậu à, Tomo"]
    # Phase 1 runs afterwards with other words: they become a suggestion, not a replacement.
    fresh = Bible(
        series="S",
        characters=[
            Character(id="rin", name="Rin"),
            Character(id=tomo.id, name="Tomo", name_vi="Tô"),
        ],
        edges=[Edge(src="rin", dst=tomo.id, self_term="tôi", other_term="cậu", terms_from="llm")],
        glossary=[GlossaryEntry(source="Moon Gate", target="Cổng Nguyệt")],
    )
    bible.glossary.append(GlossaryEntry(source="Moon Gate", target="Cổng Trăng", origin=REFERENCE))
    merged = merge_bibles(bible, fresh, volume=1)
    kept = merged.effective_edge("rin", tomo.id, (1, 1, 1))
    assert kept is not None and (kept.self_term, kept.other_term) == ("tớ", "cậu")
    assert any(p.self_term == "tôi" for p in merged.proposals)
    assert merged.glossary[0].target == "Cổng Trăng"
    merged_tomo = merged.by_name("Tomo")
    assert merged_tomo is not None and merged_tomo.name_vi == "Tomo"


def test_a_stopped_learn_goes_on_with_the_batches_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(learn, "batches", partial(learn.batches, limit=1_500))
    settings, vid = _volume(tmp_path)
    settings = settings.model_copy(update={"concurrency": 1})
    services.add_reference(settings, vid, _vi_file(tmp_path))
    whole = MockProvider(responder=_reply)
    _mock_runner(monkeypatch, whole)
    other, theirs = _volume(tmp_path / "other")
    services.add_reference(other, theirs, _vi_file(tmp_path / "other"))
    at_once = services.learn_from_reference(other, theirs)
    total = len(whole.calls)
    assert total >= 4

    cancel = threading.Event()

    def stopping(request: LLMRequest) -> str:
        if len(mock.calls) == 3:
            cancel.set()
        if len(mock.calls) == 5:
            raise ProviderError("trả lời hỏng")
        return _reply(request)

    mock = MockProvider(responder=stopping)
    _mock_runner(monkeypatch, mock)
    with pytest.raises(Cancelled):
        services.learn_from_reference(settings, vid, cancel=cancel)
    assert len(mock.calls) == 3
    # One batch fails for good: what the others said is merged, and only it is asked again.
    first = services.learn_from_reference(settings, vid)
    assert (first.batches, first.failed_batches, len(mock.calls)) == (total, 1, total)
    second = services.learn_from_reference(settings, vid)
    assert (second.failed_batches, len(mock.calls)) == (0, total + 1)
    assert second.dropped == at_once.dropped
    with open_db(settings.db_path) as conn, open_db(other.db_path) as conn2:
        got, want = load_bible(conn, 1), load_bible(conn2, 1)
    assert {(e.src, e.dst, e.self_term) for e in got.edges} == {
        (e.src, e.dst, e.self_term) for e in want.edges
    }
    # A run that heard every batch is over: learning again asks again.
    services.learn_from_reference(settings, vid)
    assert len(mock.calls) == total + 1 + total


def test_removing_the_translation_removes_the_answers_about_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(learn, "batches", partial(learn.batches, limit=1_500))
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    cancel = threading.Event()

    def stopping(request: LLMRequest) -> str:
        cancel.set()
        return _reply(request)

    _mock_runner(monkeypatch, MockProvider(responder=stopping))
    with pytest.raises(Cancelled):
        services.learn_from_reference(settings, vid, cancel=cancel)

    def kept() -> int:
        with open_db(settings.db_path) as conn:
            return len(repo.list_events(conn, volume_id=vid, kind=learn.REPLY_EVENT))

    assert kept() >= 1
    # Not under a run that is still learning: its next answer would be stored after this.
    with services.volume_lock(settings, vid), pytest.raises(StoreError, match="lượt chạy khác"):
        services.remove_reference(settings, vid)
    services.remove_reference(settings, vid)
    assert kept() == 0


def test_a_reimport_keeps_the_answers_of_a_stopped_learn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(learn, "batches", partial(learn.batches, limit=1_500))
    settings, vid = _volume(tmp_path)
    settings = settings.model_copy(update={"concurrency": 1})
    services.add_reference(settings, vid, _vi_file(tmp_path))
    cancel = threading.Event()

    def stopping(request: LLMRequest) -> str:
        if len(mock.calls) == 2:
            cancel.set()
        return _reply(request)

    mock = MockProvider(responder=stopping)
    _mock_runner(monkeypatch, mock)
    with pytest.raises(Cancelled):
        services.learn_from_reference(settings, vid, cancel=cancel)
    with open_db(settings.db_path) as conn:
        new = reimport_volume(conn, vid, None, books_dir=settings.books_dir).volume_id
    services.add_reference(settings, new, _vi_file(tmp_path))
    assert services.learn_from_reference(settings, new).batches == len(mock.calls)


def test_learning_needs_a_reference_and_runs_under_budget_and_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    with pytest.raises(StoreError) as err:
        services.learn_from_reference(settings, vid)
    assert code_of(err.value) == ("reference_missing", {})
    services.add_reference(settings, vid, _vi_file(tmp_path))

    lock_dir = settings.data_dir / "locks"
    lock_dir.mkdir(exist_ok=True)
    other = filelock.open_lock_file(lock_dir / f"volume-{vid}.lock")
    assert filelock.try_lock(other)
    try:
        with pytest.raises(StoreError, match="đang được một lượt chạy khác"):
            services.learn_from_reference(settings, vid)
    finally:
        other.close()

    # A priced model and a zero cap: refused before any call is sent.
    provider = MockProvider(responder=_reply)
    capped = settings.model_copy(
        update={
            "budget_usd": 0.0,
            "prescan_map": ModelChoice(provider="echo", model="deepseek-flash"),
        }
    )
    _mock_runner(monkeypatch, provider)
    with pytest.raises(BudgetExceededError):
        services.learn_from_reference(capped, vid)
    assert provider.calls == []


def test_dry_run_changes_nothing(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    with open_db(settings.db_path) as conn:
        before = load_bible(conn, repo.get_volume(conn, vid).series_id).digest()
    result = services.learn_from_reference(settings, vid)  # echo provider
    assert result.dry_run and result.added == 0
    with open_db(settings.db_path) as conn:
        assert load_bible(conn, repo.get_volume(conn, vid).series_id).digest() == before
        assert repo.latest_event(conn, volume_id=vid, kind=services.REFERENCE_EVENT) is None


# ------------------------------------------------------------------ style examples + prompt
def test_examples_are_picked_set_and_cleared(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    view = services.style_examples(settings, vid)
    assert view.candidates and view.chosen == []
    assert all(c.words <= learn.EXAMPLE_MAX_WORDS and c.dialogue for c in view.candidates)

    saved = services.set_style_examples(settings, vid, ids=None, revision=view.revision)
    auto = services.style_examples(settings, vid).chosen
    assert 1 <= len(auto) <= 4 and len({x.chapter for x in auto}) == len(auto)

    first = view.candidates[0]
    services.set_style_examples(settings, vid, ids=[first.id], revision=saved.revision)
    chosen = services.style_examples(settings, vid).chosen
    assert [(x.source, x.target) for x in chosen] == [(first.source, first.target)]

    with pytest.raises(ValueError):
        services.set_style_examples(settings, vid, ids=["9-9999"], revision=None)
    with pytest.raises(services.BibleConflictError):
        services.set_style_examples(settings, vid, ids=[], revision="stale")
    services.set_style_examples(settings, vid, ids=[], revision=None)
    assert services.style_examples(settings, vid).chosen == []


def test_prompt_is_unchanged_without_examples_and_shows_them_when_set() -> None:
    bible = Bible(series="S", style_notes="Giọng hài.")
    plain = system_prompt(bible)
    assert STYLE_EXAMPLES_HEADING not in plain
    # Identical bytes to the prompt before the feature: the bible JSON has no new key either.
    assert "style_examples" not in bible.canonical_json()
    assert plain.endswith("## Ghi chú của biên tập\n\nGiọng hài.")

    bible.style_examples = [StyleExample(source="“Wait,” Rin said.", target="“Chờ đã,” Rin nói.")]
    shown = system_prompt(bible)
    assert shown.startswith(plain)
    assert STYLE_EXAMPLES_HEADING in shown and "VI: “Chờ đã,” Rin nói." in shown


def test_a_bible_with_too_many_examples_is_refused(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    view = services.bible_view(settings, vid)
    bible = view.bible.model_copy(
        update={"style_examples": [StyleExample(source="a", target="b")] * 6}
    )
    with pytest.raises(ValueError, match="văn mẫu"):
        services.replace_bible(settings, vid, bible, revision=view.revision)


# ------------------------------------------------------------------ API and CLI
def _wait(client: TestClient, job_id: int) -> dict[str, object]:
    for _ in range(400):
        row: dict[str, object] = client.get(f"/api/v1/jobs/{job_id}").json()
        if row["status"] != "running":
            return row
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_api_upload_view_examples_learn_and_remove(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    url = f"/api/v1/volumes/{vid}/reference"
    assert client.get(url).json() is None
    vi = _vi_file(tmp_path).read_bytes()
    epub_mime = "application/epub+zip"

    bad = client.post(url, files={"file": ("x.pdf", b"%PDF-1.7 not a book", "application/pdf")})
    assert (bad.status_code, bad.json()["code"]) == (
        422,
        "format_pdf",
    )  # the shared upload check names it
    other = _vi_file(tmp_path, seed=99).read_bytes()
    wrong = client.post(url, files={"file": ("other.epub", other, epub_mime)})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "reference_mismatch")
    missing = client.post(
        f"/api/v1/volumes/{vid + 99}/reference", files={"file": ("vi.epub", vi, epub_mime)}
    )
    assert missing.status_code == 404

    added = client.post(url, files={"file": ("vi.epub", vi, epub_mime)})
    assert added.status_code == 201 and added.json()["file_name"] == "vi.epub"
    assert client.get(url).json()["stats"]["chapters_matched"] == 3
    # The uploaded copy is not kept: only the alignment JSON is.
    assert not list(settings.data_dir.rglob("vi.epub"))

    examples = client.get(f"{url}/examples").json()
    assert examples["candidates"] and examples["chosen"] == []
    put = client.put(f"{url}/examples", json={"ids": None, "revision": examples["revision"]})
    assert put.status_code == 200
    stale = client.put(f"{url}/examples", json={"ids": [], "revision": examples["revision"]})
    assert stale.status_code == 409
    fresh = client.get(f"{url}/examples").json()["revision"]
    unknown = client.put(f"{url}/examples", json={"ids": ["9-9999"], "revision": fresh})
    assert (unknown.status_code, unknown.json()["code"]) == (422, "example_unknown")

    job = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "reference-learn"})
    assert job.status_code == 200
    row = _wait(client, job.json()["job_id"])
    assert (row["status"], row["kind"]) == ("done", "reference-learn")

    assert client.delete(url).json() == {"removed": True}
    assert client.get(url).json() is None
    learn_again = client.post(f"/api/v1/volumes/{vid}/jobs", json={"kind": "reference-learn"})
    row = _wait(client, learn_again.json()["job_id"])
    assert row["status"] == "failed"


def test_cli_reference_commands(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings, vid = _volume(tmp_path)
    data = ["--data-dir", str(settings.data_dir)]
    v = str(vid)
    assert cli.main([*data, "reference", v]) == 0
    assert "chưa có bản dịch tham khảo" in capsys.readouterr().out
    assert cli.main([*data, "reference", v, "add", str(_vi_file(tmp_path))]) == 0
    out = capsys.readouterr().out
    assert "3/3 chương khớp" in out and "chỉ nằm trên máy này" in out
    assert cli.main([*data, "--dry-run", "reference", v, "learn"]) == 0
    assert "sổ tay không đổi" in capsys.readouterr().out
    assert cli.main([*data, "reference", v, "examples", "--auto"]) == 0
    assert "đoạn văn mẫu" in capsys.readouterr().out
    assert cli.main([*data, "reference", v, "remove"]) == 0
    assert "đã xóa" in capsys.readouterr().out


def test_cli_only_learning_is_paid() -> None:
    learn_args = cli.build_parser().parse_args(["reference", "1", "learn"])
    add_args = cli.build_parser().parse_args(["reference", "1", "add", "x.epub"])
    assert cli.spending._paid(learn_args) and not cli.spending._paid(add_args)


# ---------------------------------------------------------------- review fixes
@pytest.mark.parametrize("n", [500, 2000, 3000, 8000])
def test_a_wide_count_difference_keeps_the_work_bounded(n: int) -> None:
    # A translator who splits 600 of 2000 paragraphs: the band used to grow with the count
    # difference, making the work O(n * m) (minutes and gigabytes). Counted, not timed: a slow
    # or busy machine must not fail it.
    first, last = aligner._corridor(n, n * 13 // 10)
    cells = sum(b - a + 1 for a, b in zip(first, last, strict=True))
    assert cells <= max(aligner._MAX_CELLS, (n + 1) * (2 * aligner._BAND_MAX + 1))


def test_the_narrow_band_still_pairs_every_paragraph(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(aligner, "_MAX_CELLS", 10_000)  # what a very long chapter falls back to
    en = [f"Paragraph {i} goes on for a while, like a real one does." for i in range(300)]
    vi: list[str] = []
    for i in range(300):
        if i % 10 < 3:
            vi += [f"Đoạn {i} phần một.", f"Đoạn {i} phần hai kéo dài thêm."]
        else:
            vi.append(f"Đoạn {i} kéo dài một lúc, như một đoạn thật.")
    beads = align_paragraphs(en, vi)
    assert sorted(i for b in beads for i in b.en) == list(range(300))
    assert sorted(j for b in beads for j in b.vi) == list(range(len(vi)))


def test_decomposed_vietnamese_from_the_model_still_matches() -> None:
    import unicodedata

    nfd = unicodedata.normalize("NFD", "tớ")
    assert nfd != "tớ" and learn._str(nfd) == "tớ"
    assert learn._norm(nfd) == learn._norm("tớ")


def test_learning_something_new_needs_the_notebook_reviewed_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    with open_db(settings.db_path) as conn:
        repo.add_event(conn, volume_id=vid, kind="prescan.done", payload={})
        repo.approve_bible(conn, vid)
        assert repo.bible_approved(conn, vid)
    _mock_runner(monkeypatch, MockProvider(responder=_reply))
    services.learn_from_reference(settings, vid)
    with open_db(settings.db_path) as conn:
        assert not repo.bible_approved(conn, vid)
        repo.approve_bible(conn, vid)
        assert repo.bible_approved(conn, vid)


def test_a_later_volumes_words_start_a_new_anchor_instead_of_rewriting_an_earlier_one() -> None:
    # Volume 1's guess (unreviewed) holds from the start of the series; a translation of
    # volume 3 that says otherwise must not rewrite how volumes 1 and 2 read.
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")],
        edges=[Edge(src="rin", dst="tomo", self_term="tôi", other_term="cậu", terms_from="llm")],
    )
    tally = learn.Tally()
    tally.spelling.update({"rin": "Rin", "tomo": "Tomo"})
    tally.address[("rin", "tomo")] = Counter({("anh", "em", ""): 2})
    report = learn.merge_learned(bible, tally, volume=3)
    first = bible.effective_edge("rin", "tomo", (1, 1, 1))
    assert first is not None and (first.self_term, first.other_term) == ("tôi", "cậu")
    later = bible.effective_edge("rin", "tomo", (3, 1, 1))
    assert later is not None and (later.self_term, later.other_term) == ("anh", "em")
    assert later.terms_from == REFERENCE and later.anchor is not None
    assert report.added == 1 and report.updated == 0


def test_a_reimported_volume_shows_its_translation_as_stale(tmp_path: Path) -> None:
    # A reimport makes a new volume (new segment ids): the pairing follows it so the panel
    # says "add the file again" instead of silently forgetting it, and leaves no orphan copy.
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    new = services.reimport(settings, vid, force=True).volume_id
    assert new != vid
    assert not reference_path(settings.data_dir, vid).exists()
    view = services.reference_view(settings, new)
    assert view is not None and view.stale
    for call in (
        lambda: services.learn_from_reference(settings, new),
        lambda: services.style_examples(settings, new),
    ):
        with pytest.raises(StoreError) as err:
            call()
        assert code_of(err.value) == ("reference_stale", {})
    services.add_reference(settings, new, _vi_file(tmp_path))
    fresh = services.reference_view(settings, new)
    assert fresh is not None and not fresh.stale


def test_a_txt_of_unknown_encoding_asks_for_utf8(tmp_path: Path) -> None:
    # There is no encoding choice for a reference file: the import's "pick an encoding"
    # advice would send the user looking for an option that does not exist here.
    txt = tmp_path / "ban-dich.txt"
    txt.write_bytes(bytes(range(0x80, 0x100)) * 40)
    with pytest.raises(FormatError) as err:
        read_reference(txt)
    assert code_of(err.value) == ("reference_encoding", {})
    assert "UTF-8" in str(err.value)


def test_phase1_rerun_keeps_reference_proposals() -> None:
    prop = Edge(
        src="rin",
        dst="tomo",
        self_term="tớ",
        other_term="cậu",
        source_volume=1,
        terms_from=REFERENCE,
    )
    old = Bible(
        series="S",
        characters=[
            Character(id="rin", code="rn", name="Rin"),
            Character(id="tomo", code="tm", name="Tomo"),
        ],
        edges=[Edge(src="rin", dst="tomo", self_term="tôi", other_term="bạn", status="confirmed")],
        proposals=[prop],
    )
    merged = merge_bibles(old, Bible(series="S"), volume=1, replace=True)
    assert [(p.self_term, p.other_term) for p in merged.proposals] == [("tớ", "cậu")]


def test_call_name_change_on_matching_edge_counts_as_updated() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="rin", code="rn", name="Rin"),
            Character(id="tomo", code="tm", name="Tomo"),
        ],
        edges=[Edge(src="rin", dst="tomo", self_term="tôi", other_term="cậu", source_volume=1)],
    )
    tally = learn.Tally()
    tally.address[("rin", "tomo")] = Counter({("tôi", "cậu", "Tomo-kun"): 2})
    report = learn.merge_learned(bible, tally, volume=1)
    assert report.updated == 1 and report.confirmed == 0
    assert bible.edges[0].call_name == "Tomo-kun"


def test_ctrl_c_ends_the_wait_before_a_retry_while_learning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings, vid = _volume(tmp_path)
    services.add_reference(settings, vid, _vi_file(tmp_path))
    busy = InterruptedWait(_reply, good=0)
    monkeypatch.setattr(services.runners, "make_provider", lambda *_a, **_k: busy)
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        services.learn_from_reference(settings, vid)
    assert time.monotonic() - started < 10
    assert busy.calls <= settings.concurrency


def test_ask_batches_stops_queued_batches_on_fatal_error() -> None:
    seen: list[int] = []

    def boom(_req: object) -> str:
        seen.append(1)
        raise FatalProviderError("bad key")

    runner = LLMRunner(MockProvider(responder=boom), retry=RetryPolicy(attempts=1))
    groups = [[learn.PairText(chapter=1, en="a", vi="b")] for _ in range(6)]
    with pytest.raises(FatalProviderError):
        learn.ask_batches(
            runner,
            "m",
            groups,
            ["Rin"],
            concurrency=1,
            progress=lambda _f, _m: None,
            cancel=threading.Event(),
            before_call=lambda _m: None,
        )
    assert len(seen) == 1


def test_a_batch_waiting_for_off_peak_hours_is_not_sent_after_a_fatal_error() -> None:
    waiting, failed, sent = threading.Event(), threading.Event(), []

    def boom(_req: object) -> str:
        sent.append(1)
        assert waiting.wait(5)
        threading.Timer(0.2, failed.set).start()
        raise FatalProviderError("bad key")

    entered = iter([False, True])  # the second batch has to wait

    def gate(_model: str) -> None:
        if next(entered):
            waiting.set()
            assert failed.wait(5)

    with pytest.raises(FatalProviderError):
        learn.ask_batches(
            LLMRunner(MockProvider(responder=boom)),
            "m",
            [[learn.PairText(chapter=1, en="a", vi="b")] for _ in range(2)],
            ["Rin"],
            concurrency=2,
            progress=lambda _f, _m: None,
            cancel=threading.Event(),
            before_call=gate,
        )
    assert len(sent) == 1


def test_reference_upload_rejects_over_256mb_with_413(tmp_path: Path) -> None:
    from yomiflow.engines.align.reader import MAX_REFERENCE_BYTES

    settings, vid = _volume(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    reply = client.post(
        f"/api/v1/volumes/{vid}/reference",
        headers={"content-length": str(MAX_REFERENCE_BYTES + (128 << 10))},
        content=b"",
    )
    assert reply.status_code == 413 and reply.json()["code"] == "reference_too_large"


def test_learn_refuses_free_model_and_prompt_versions_stay_distinct(tmp_path: Path) -> None:
    from yomiflow.engines.translate import prompt
    from yomiflow.infra.llm.errors import ProviderError

    settings, vid = _volume(tmp_path)
    settings = settings.model_copy(
        update={"prescan_map": ModelChoice(provider="openrouter", model="foo/bar:free")}
    )
    with pytest.raises(ProviderError) as err:
        services.learn_from_reference(settings, vid)
    found = code_of(err.value)
    assert found is not None and found[0] == "free_model_refused"

    plain = Bible(series="S")
    notes_only = Bible(series="S", translator_notes=True)
    ex = StyleExample(source="Hi.", target="Chào.", chapter=1)
    ex_only = Bible(series="S", style_examples=[ex])
    both = Bible(series="S", translator_notes=True, style_examples=[ex])
    versions = {prompt.prompt_version(b) for b in (plain, notes_only, ex_only, both)}
    assert len(versions) == 4 and prompt.prompt_version(plain) == "p2-v5"
