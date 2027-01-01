"""Phase 2 translation engine: sessions, batching, repair, fallback, resume, locks and export."""

from __future__ import annotations

import re
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub
from support.pipeline import make_runner as _runner
from support.pipeline import make_translator as _translator
from support.pipeline import run_mock_prescan as _prescan
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Anchor, Character, Edge, ScenePov
from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.markup import text_of
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.translate.dryrun import echo_reply
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RouteEntry
from yomiflow.infra.llm.errors import (
    FatalProviderError,
    LLMError,
    ProviderError,
    RateLimitError,
    RefusalError,
    RequestRejectedError,
    TransientError,
    TruncatedError,
)
from yomiflow.infra.llm.mock import EchoProvider, MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub


def test_import_structure(tmp_path: Path) -> None:
    _, conn, vol = fixture_volume(tmp_path)
    chapters = repo.list_chapters(conn, vol)
    assert [c.title for c in chapters] == ["Chapter One", "Chapter Two"]
    assert [len(repo.list_scenes(conn, c.id)) for c in chapters] == [4, 1]
    segs = repo.list_segments(conn, chapter_id=chapters[0].id)
    assert [s.ordinal for s in segs] == list(range(1, 9))
    utts = repo.list_utterances(conn, [s.id for s in segs])
    assert len(utts) == 4


def test_translate_export_and_toc(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert stats.segments_failed == 0 and stats.scenes == 5
    assert repo.get_volume(conn, vol).status == "translated"
    # prefix stability: every call of a chapter starts with the same system+chapter+ack
    ch1 = [c for c in mock.calls if "Chapter One" in c.messages[1].content]
    assert len(ch1) == 4
    assert all(c.messages[:3] == ch1[0].messages[:3] for c in ch1)
    assert ch1[-1].messages[3].content.startswith("Cảnh 1.")  # history replayed in order
    report = export_volume(conn, vol, tmp_path / "vi.epub", run_epubcheck=False)
    assert report.applied == 12 and report.untranslated == 0 and not report.failed
    out = EpubBook.open(tmp_path / "vi.epub")
    assert out.metadata("language") == ["vi"]
    ch2 = out.document("OEBPS/Text/ch02.xhtml").getroot()
    body_text = text_of(ch2)
    assert "VI·She said, “" in body_text
    assert 'epub:type="noteref"' in out.read_bytes("OEBPS/Text/ch02.xhtml").decode()
    nav = out.read_bytes("OEBPS/nav.xhtml").decode()
    assert "VI·Chapter One" in nav
    with zipfile.ZipFile(tmp_path / "vi.epub") as zf:
        assert zf.infolist()[0].filename == "mimetype"


def test_resume_after_cancel_does_not_repay(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    cancel = threading.Event()
    mock = MockProvider(responder=translator_responder)

    def progress(frac: float, _msg: str) -> None:
        if frac >= 0.4:
            cancel.set()

    with pytest.raises(Cancelled):
        Translator(
            db,
            runner=_runner(mock),
            model="mock-model",
            concurrency=1,
            progress=progress,
            cancel=cancel,
        ).translate_volume(vol)
    paid = len(mock.calls)
    assert 0 < paid < 5
    mock2 = MockProvider(responder=translator_responder)
    stats = _translator(db, mock2).translate_volume(vol)
    assert len(mock2.calls) == 5 - paid
    assert stats.scenes_reused == paid


def test_human_lock_survives_bible_retranslation(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    _translator(db, mock).translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    rin_line = next(s for s in segs if "Good morning" in s.plain_text)
    repo.set_human_translation(conn, segment_id=rin_line.id, text="“Chào buổi sáng,” Rin nói.")
    # the bible changes for Rin: every scene where she appears is redone, in order
    bible = load_bible(conn, repo.get_volume(conn, vol).series_id)
    bible.edges[0].self_term = "mình"
    save_bible(conn, repo.get_volume(conn, vol).series_id, bible)
    before = len(mock.calls)
    stats = _translator(db, mock).retranslate_for_bible(vol, {"rin"})
    assert stats.scenes == 2 and len(mock.calls) == before + 2
    assert "mình" in mock.calls[-1].messages[1].content  # new snapshot in the prompt
    tr = repo.get_translations(conn, [rin_line.id])[rin_line.id]
    assert tr.text == "“Chào buổi sáng,” Rin nói." and tr.human_locked
    # the locked line was not requested, but it is in the history the model sees
    req = next(c for c in mock.calls[before:] if "Chapter One" in c.messages[1].content)
    assert f"[{rin_line.ordinal}]" not in req.messages[-1].content.splitlines()[0]


def test_replay_one_scene(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _translator(db, mock).translate_volume(vol)
    ch1 = repo.list_chapters(conn, vol)[0]
    third = repo.list_scenes(conn, ch1.id)[2]
    before = len(mock.calls)
    _translator(db, mock).retranslate_scene(third.id)
    assert len(mock.calls) == before + 1
    last = mock.calls[-1]
    assert len(last.messages) == 3 + 2 * 2 + 1  # prefix + two replayed scenes + request


def test_repair_round_fixes_placeholders(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ch2 = repo.list_chapters(conn, vol)[1]
    segs = repo.list_segments(conn, chapter_id=ch2.id)
    broken = "\n".join(f"[{s.ordinal}] mất thẻ" for s in segs)

    def responder(req: LLMRequest) -> str:
        last = req.messages[-1].content
        if last.startswith("Viết lại"):
            return translator_responder(req)
        return broken

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock).translate_volume(vol, chapter_ids=[ch2.id])
    assert stats.segments_failed == 0
    texts = repo.get_translations(conn, [s.id for s in segs])
    # Only lines whose source leaves no doubt where the tags go are put right without asking.
    kept = {s.source_text for s in segs if "mất thẻ" in texts[s.id].text}
    assert all(re.sub(r"^(<t\d+/?>)+|(</?t\d+/?>)+$", "", t).count("<t") == 0 for t in kept)
    assert any(t.text.startswith("VI·") and "<t" in t.text for t in texts.values())
    assert any(c.messages[-1].content.startswith("Viết lại") for c in mock.calls)


def test_refusal_falls_back_to_other_family_and_flags(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ch2 = repo.list_chapters(conn, vol)[1]
    primary = MockProvider([RefusalError("nope")])
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=_runner(primary),
        model="m",
        fallback=(_runner(backup), "other-model"),
        concurrency=1,
    )
    stats = t.translate_volume(vol, chapter_ids=[ch2.id])
    assert stats.fallback_scenes == 1
    trs = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, chapter_id=ch2.id)])
    assert {tr.flag for tr in trs.values()} == {"fallback"}
    assert {tr.model for tr in trs.values()} == {"other-model"}


def test_cache_reused_after_clearing_translations(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _translator(db, mock).translate_volume(vol)
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    repo.clear_machine_translations(conn, segment_ids=ids)
    before = len(mock.calls)
    stats = _translator(db, mock).translate_volume(vol)
    assert len(mock.calls) == before and stats.segments_cached == len(ids)


def test_a_line_said_twice_is_asked_twice(tmp_path: Path) -> None:
    # Two short scenes of one part. The second time someone else says it, to someone else.
    body = "<p>Rin waited.</p><p>“Come on.”</p><hr/><p>“Come on.”</p><hr/><p>Tomo left.</p>"
    db = tmp_path / "s.db"
    conn = connect(db)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", body)])
    vol = import_epub(conn, epub, books_dir=tmp_path / "books")
    said = {2: "“Đi thôi cậu.”", 3: "“Đi nào anh.”"}

    def by_place(request: LLMRequest) -> str:
        out = translator_responder(request)
        return "\n".join(
            f"[{n}] {said[n]}" if (n := int(line[1 : line.index("]")])) in said else line
            for line in out.splitlines()
        )

    def stored() -> list[str]:
        segs = repo.list_segments(conn, volume_id=vol)
        trs = repo.get_translations(conn, [s.id for s in segs])
        return [trs[s.id].text for s in segs if s.plain_text == "“Come on.”"]

    mock = MockProvider(responder=by_place)
    _translator(db, mock).translate_volume(vol)
    assert stored() == list(said.values())
    # Lost and answered from the cache, each gets its own answer back.
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    repo.clear_machine_translations(conn, segment_ids=ids)
    before = len(mock.calls)
    _translator(db, mock).translate_volume(vol)
    assert stored() == list(said.values()) and len(mock.calls) == before


@pytest.mark.parametrize("fallback", ["spare", "m"])  # listed twice, or the one that refused
def test_a_refused_scene_asks_each_model_once(tmp_path: Path, fallback: str) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ch2 = repo.list_chapters(conn, vol)[1]

    def refuse(_request: LLMRequest) -> str:
        raise RefusalError("no")

    mock = MockProvider(responder=refuse)
    t = Translator(
        db,
        runner=_runner(mock),
        model="m",
        chain=[RouteEntry(_runner(mock), "spare", "x")] * 2,
        fallback=(_runner(mock), fallback),
        concurrency=1,
    )
    t.translate_volume(vol, chapter_ids=[ch2.id])
    whole = [
        c.model for c in mock.calls if c.messages[-1].content == mock.calls[0].messages[-1].content
    ]
    assert whole == ["m", "spare"]


def test_echo_provider_dry_run(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    echo = EchoProvider(echo_reply)
    run_prescan(
        db,
        vol,
        map_runner=LLMRunner(echo),
        map_model="echo",
        reduce_runner=LLMRunner(echo),
        reduce_model="echo",
    )
    stats = Translator(db, runner=LLMRunner(echo), model="echo").translate_volume(vol)
    assert stats.segments_failed == 0


def test_paid_jobs_after_a_dry_run_never_replay_its_echo(tmp_path: Path) -> None:
    # Review of the dry-run fix: retranslate/refine/fix replayed echo turns to a paid model.
    db, conn, vol = fixture_volume(tmp_path)
    Translator(db, runner=LLMRunner(EchoProvider(echo_reply)), model="echo").translate_volume(vol)
    chapter = repo.list_chapters(conn, vol)[0]
    last = repo.list_scenes(conn, chapter.id)[-1]
    mock = MockProvider(responder=translator_responder)
    _translator(db, mock).retranslate_scene(last.id)
    ids = [s.id for s in repo.list_segments(conn, chapter_id=chapter.id)]
    assert all(t.model != "echo" for t in repo.get_translations(conn, ids).values())
    # Earlier scenes are translated for real on the way, not replayed from echo turns.
    replayed = [
        m.content
        for call in mock.calls
        for m in call.messages
        if m.role == "assistant" and m.content.startswith("[")  # scene answers, not "Đã đọc."
    ]
    assert replayed and all("VI·" in answer for answer in replayed)
    # Chapter 2 lost its echo and is untranslated now: the queue must not skip the volume.
    assert repo.get_volume(conn, vol).status == "translating"


def test_a_dry_run_prescan_does_not_count_for_a_paid_run(tmp_path: Path) -> None:
    # Review of the dry-run fix: an echo prescan.done made a paid run skip Phase 1.
    from yomiflow.usecases import planning
    from yomiflow.usecases.config import Settings

    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = fixture_volume(tmp_path)[0].parent / "src.epub"
    with connect(settings.db_path) as c:
        vol = import_epub(c, epub, books_dir=settings.books_dir, series="S")
    echo = EchoProvider(echo_reply)
    run_prescan(
        settings.db_path,
        vol,
        map_runner=LLMRunner(echo),
        map_model="echo",
        reduce_runner=LLMRunner(echo),
        reduce_model="echo",
    )
    assert planning.paid_stages(settings.all_on("echo"), vol) == ("translate",)
    assert "prescan_map" in planning.paid_stages(settings, vol)


def test_a_real_run_translates_what_a_dry_run_only_echoed(tmp_path: Path) -> None:
    # A dry run is a preview: its echoed English must not count as done for a paid run.
    db, conn, vol = fixture_volume(tmp_path)
    Translator(db, runner=LLMRunner(EchoProvider(echo_reply)), model="echo").translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    repo.set_human_translation(conn, segment_id=segs[0].id, text="Bản sửa tay")
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert mock.calls and stats.segments_written == len(segs) - 1
    trs = repo.get_translations(conn, [s.id for s in segs])
    assert trs[segs[0].id].text == "Bản sửa tay"
    assert {t.model for sid, t in trs.items() if sid != segs[0].id} == {"mock-model"}


def test_sessions_carry_scene_breaks_pronoun_pairs_and_previous_part(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    seen: list[LLMRequest] = []

    def spy(req: LLMRequest) -> str:
        seen.append(req)
        return translator_responder(req)

    mock = MockProvider(responder=spy)
    _prescan(db, vol, mock)
    seen.clear()
    _translator(db, mock).translate_volume(vol)
    chapter_msgs = {r.messages[1].content for r in seen}
    assert any("— Cảnh mới —" in m for m in chapter_msgs)
    asks = [r.messages[-1].content for r in seen]
    assert any("Xưng hô trong cảnh này" in a and "tớ / cậu" in a for a in asks)

    # A one-scene-per-session cap: later parts open with the end of the part before them.
    db2, _c2, vol2 = fixture_volume(tmp_path / "small")
    mock2 = MockProvider(responder=spy)
    _prescan(db2, vol2, mock2)
    seen.clear()
    _translator(db2, mock2, session_cap=1).translate_volume(vol2)
    tails = [r.messages[1].content for r in seen if "Cuối phần trước" in r.messages[1].content]
    assert tails and all("\nVI " in t for t in tails)


def test_bible_retranslation_keeps_old_text_when_new_call_fails(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    _translator(db, mock).translate_volume(vol)
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    refusing = MockProvider(responder=lambda _req: (_ for _ in ()).throw(RefusalError("no")))
    stats = _translator(db, refusing).retranslate_for_bible(vol, {"rin"})
    assert stats.segments_failed > 0
    trs = repo.get_translations(conn, ids)
    assert len(trs) == len(ids)  # nothing was wiped
    assert {t.flag for t in trs.values() if t.flag} == {"stale"}
    assert repo.get_volume(conn, vol).status == "translated"


def test_fallback_output_is_not_served_from_cache_as_primary(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ch2 = repo.list_chapters(conn, vol)[1]
    t = Translator(
        db,
        runner=_runner(MockProvider([RefusalError("nope")])),
        model="m",
        fallback=(_runner(MockProvider(responder=translator_responder)), "other-model"),
        concurrency=1,
    )
    t.translate_volume(vol, chapter_ids=[ch2.id])
    ids = [s.id for s in repo.list_segments(conn, chapter_id=ch2.id)]
    repo.clear_machine_translations(conn, segment_ids=ids)
    again = MockProvider(responder=translator_responder)
    Translator(db, runner=_runner(again), model="m").translate_volume(vol, chapter_ids=[ch2.id])
    assert len(again.calls) == 1  # no cache hit for fallback text


def test_truncated_scene_is_retried_in_halves_and_the_chapter_continues(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    cut_once: list[str] = []

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        # The first full request of a four-segment scene loops until the output limit.
        if "Cảnh 1." in user and "[1] [2] [3] [4]" in user and not cut_once:
            cut_once.append(user)
            raise TruncatedError("cut", partial_text="[1] lặp lặp lặp")
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert cut_once
    assert stats.segments_failed == 0
    segs = repo.list_segments(conn, volume_id=vol)
    assert len(repo.get_translations(conn, [s.id for s in segs])) == len(segs)
    halves = [c.messages[-1].content for c in mock.calls if c.messages[-1].content != cut_once[0]]
    assert any("[1] [2]" in h and "[3]" not in h for h in halves)


def test_large_scene_is_sent_in_batches_that_fit_the_output_budget(tmp_path: Path) -> None:
    # A scene whose estimated Vietnamese output exceeds max_output_tokens was always sent
    # whole, paid for a truncated reply, then split. Batches must fit from the first call.
    para = "Rin walked along the river and thought about the long road ahead of them. " * 5
    body = "".join(f"<p>{i}. {para}</p>" for i in range(6))
    epub = build_epub(tmp_path / "big.epub", [Chapter("c.xhtml", "Big", body)])
    db = tmp_path / "state.db"
    conn = connect(db)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    truncated: list[str] = []

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        wanted = user.splitlines()[0].count("[")
        if wanted * 95 * 2.4 > (request.max_output_tokens or 0):  # ~95 source tokens per paragraph
            truncated.append(user)
            raise TruncatedError("cut", partial_text="[1] ...")
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock, max_output_tokens=600).translate_volume(vol)
    assert truncated == []
    assert stats.segments_failed == 0
    segs = repo.list_segments(conn, volume_id=vol)
    assert len(repo.get_translations(conn, [s.id for s in segs])) == 6
    scene_calls = [c for c in mock.calls if "Cảnh" in c.messages[-1].content]
    assert len(scene_calls) >= 3
    # later batches see the earlier batches' answers as previous turns of the same session
    assert any("VI·" in m.content for m in scene_calls[-1].messages if m.role == "assistant")


def _seg(ordinal: int, chars: int) -> repo.SegmentRow:
    return repo.SegmentRow(
        id=ordinal,
        volume_id=1,
        chapter_id=1,
        scene_id=1,
        ordinal=ordinal,
        doc_path="c.xhtml",
        doc_index=ordinal,
        kind="text",
        source_text="x" * chars,
        plain_text="x" * chars,
        source_hash=str(ordinal),
    )


def test_batches_send_an_oversized_segment_alone_and_count_notes(tmp_path: Path) -> None:
    t = _translator(tmp_path / "unused.db", MockProvider(), max_output_tokens=1000)  # budget 800
    big, small = _seg(1, 2000), _seg(2, 400)  # ~1204 and ~244 estimated output tokens
    assert [[s.ordinal for s in b] for b in t._batches([small, big, small], [])] == [[2], [1], [2]]
    three = [_seg(n, 420) for n in (1, 2, 3)]  # 3 x 256 = 768 fits, +6 notes x 8 = 816 does not
    assert len(t._batches(three, [])) == 1
    # utterance notes (incl. the thought suffix) push the same lines over the budget
    notes = ["1#1", "1#2(nghĩ)", "2#1", "2#2", "3#1", "3#2"]
    assert len(t._batches(three, notes)) == 2
    # Thinking keeps room for reasoning: 0.8 x 16k - 8k leaves 4.8k for the answer.
    lines = [_seg(n, 3900) for n in range(1, 6)]  # ~2.35k output tokens each
    plain = _translator(tmp_path / "u.db", MockProvider(), max_output_tokens=16_000)
    think = _translator(tmp_path / "u.db", MockProvider(), max_output_tokens=16_000, thinking="low")
    assert len(plain._batches(lines, [])) == 1 and len(think._batches(lines, [])) == 3


def test_oversized_single_segment_is_still_translated(tmp_path: Path) -> None:
    body = "<p>" + "A very long sentence that keeps going on. " * 30 + "</p><p>Short one.</p>"
    epub = build_epub(tmp_path / "big.epub", [Chapter("c.xhtml", "Big", body)])
    db = tmp_path / "state.db"
    conn = connect(db)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock, max_output_tokens=300).translate_volume(vol)
    assert stats.segments_failed == 0
    scene_calls = [c.messages[-1].content.splitlines()[0] for c in mock.calls]
    assert any(line.endswith("[1]") for line in scene_calls)
    assert any(line.endswith("[2]") for line in scene_calls)


_LONG = [
    "Rin walked along the river bank and thought about the long road ahead of them all.",
    "Tomo laughed, picked up a flat stone and sent it skipping across the slow water twice.",
    "Neither of them noticed the guild courier watching from the old bridge above the mill.",
]


def _long_volume(tmp_path: Path) -> tuple[Path, int]:
    body = "".join(f"<p>{t}</p>" for t in _LONG)
    epub = build_epub(tmp_path / "long.epub", [Chapter("c.xhtml", "Long", body)])
    db = tmp_path / "state.db"
    vol = import_epub(connect(db), epub, books_dir=tmp_path / "books", series="S")
    return db, vol


def _texts(db: Path, vol: int) -> list[str]:
    conn = connect(db)
    segs = repo.list_segments(conn, volume_id=vol)
    trs = repo.get_translations(conn, [s.id for s in segs])
    return [trs[s.id].text for s in segs]


def test_line_cut_short_goes_to_repair(tmp_path: Path) -> None:
    # A model that breaks a line mid-paragraph loses the second half; that must be repaired.
    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if request.messages[-1].content.startswith("Cảnh"):
            return reply.replace(f"VI·{_LONG[1]}", "VI·Tomo laughed,")
        return reply

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert stats.segments_failed == 0
    assert _texts(db, vol)[1] == f"VI·{_LONG[1]}"
    assert any("Viết lại" in c.messages[-1].content for c in mock.calls)


def test_merged_lines_go_to_repair(tmp_path: Path) -> None:
    # [1] carrying [2]'s text with [2] missing would print [2] twice once [2] is repaired.
    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Cảnh"):
            return f"[1] VI·{_LONG[0]} {_LONG[1]} {_LONG[2]}"
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert stats.segments_failed == 0
    assert _texts(db, vol) == [f"VI·{t}" for t in _LONG]
    repairs = [c.messages[-1].content for c in mock.calls if "Viết lại" in c.messages[-1].content]
    assert repairs and repairs[0].splitlines()[0].endswith("[1] [2] [3]")


def test_short_line_is_accepted_after_repairs_fail(tmp_path: Path) -> None:
    # A terse but valid rendering must not be left in English just because it is short.
    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        return translator_responder(request).replace(f"VI·{_LONG[1]}", "Tomo cười.")

    mock = MockProvider(responder=responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert stats.segments_failed == 0
    assert _texts(db, vol)[1] == "Tomo cười."


def test_merged_line_that_is_never_split_stays_failed(tmp_path: Path) -> None:
    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        if user.startswith("Cảnh") or "[1]" in user.splitlines()[0]:
            return f"[1] VI·{_LONG[0]} {_LONG[1]}\n[3] VI·{_LONG[2]}"  # two-way merge, ≈ 2.0x
        return translator_responder(request)

    stats = _translator(db, MockProvider(responder=responder)).translate_volume(vol)
    assert stats.segments_failed == 2  # [1] merged, [2] never delivered: both stay English


def test_short_line_survives_a_broken_or_failed_repair(tmp_path: Path) -> None:
    for mode in ("broken", "error"):
        db, vol = _long_volume(tmp_path / mode)

        def responder(request: LLMRequest, mode: str = mode) -> str:
            user = request.messages[-1].content
            if user.startswith("Viết lại"):
                if mode == "error":
                    raise RefusalError("no")
                return "[2]"  # the line is there, and empty
            return translator_responder(request).replace(f"VI·{_LONG[1]}", "Tomo cười.")

        stats = _translator(db, MockProvider(responder=responder)).translate_volume(vol)
        assert stats.segments_failed == 0, mode
        assert _texts(db, vol)[1] == "Tomo cười."
        # a soft-accepted line is not served from cache to later runs
        conn = connect(db)
        segs = repo.list_segments(conn, volume_id=vol)
        tr = repo.get_translations(conn, [segs[1].id])[segs[1].id]
        assert not tr.cache_key


def test_narrator_is_in_the_prompt_even_when_never_named(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.characters.append(
        Character(id="kaz", code="kz", name="Haruto", narrator_self="tôi", status="confirmed")
    )
    bible.edges.append(Edge(src="kaz", dst="rin", self_term="tôi", other_term="cậu"))
    bible.pov.append(ScenePov(volume=1, chapter=1, scene=0, character="kaz", status="confirmed"))
    save_bible(conn, 1, bible)
    mock.calls.clear()
    _translator(db, mock).translate_volume(vol)
    chapter_msgs = [
        c.messages[1].content for c in mock.calls if "Nguyên văn" in c.messages[1].content
    ]
    first = next(m for m in chapter_msgs if "Chapter One" in m)
    assert "Người kể chương này: kz" in first
    # kz→rin is in force: Rin is named in chapter one, and kz now counts as present too
    assert "kz→" in first.replace(" ", "")
    other = next(m for m in chapter_msgs if "Chapter Two" in m)
    assert "Người kể chương này" not in other


def test_bible_retranslation_reaches_chapters_the_character_narrates(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.characters.append(Character(id="kaz", code="kz", name="Haruto", status="confirmed"))
    bible.pov.append(ScenePov(volume=1, chapter=2, scene=0, character="kaz", status="confirmed"))
    save_bible(conn, 1, bible)
    _translator(db, mock).translate_volume(vol)
    stats = _translator(db, mock).retranslate_for_bible(vol, {"kaz"})
    assert stats.scenes > 0  # Haruto is never named, but narrates chapter two


def _rejecting(chapter_title: str, exc: Exception) -> Callable[[LLMRequest], str]:
    """Primary model that refuses every request of one chapter (its text sits in the prefix)."""

    def responder(request: LLMRequest) -> str:
        if chapter_title in request.messages[1].content:
            raise exc
        return translator_responder(request)

    return responder


def test_rejected_scene_falls_back_and_the_rest_of_its_session_skips_primary(
    tmp_path: Path,
) -> None:
    # One HTTP 400 (DeepSeek's input filter) used to abort the whole chapter.
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(
        responder=_rejecting("Chapter One", RequestRejectedError("deepseek HTTP 400", 400))
    )
    backup = MockProvider(responder=translator_responder)
    t = Translator(db, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"))
    stats = t.translate_volume(vol)
    assert stats.segments_failed == 0
    ch1, ch2 = repo.list_chapters(conn, vol)
    scenes = len(repo.list_scenes(conn, ch1.id))
    assert scenes > 1 and stats.fallback_scenes == scenes
    # the filter would reject every later scene of that session too: primary is asked once
    rejected = [c for c in primary.calls if "Chapter One" in c.messages[1].content]
    assert len(rejected) == 1
    trs1 = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, chapter_id=ch1.id)])
    trs2 = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, chapter_id=ch2.id)])
    assert {tr.flag for tr in trs1.values()} == {"fallback"}
    assert {tr.flag for tr in trs2.values()} == {None}


@pytest.mark.parametrize("with_fallback", [False, True])
def test_rejected_scene_without_a_way_out_fails_alone(tmp_path: Path, with_fallback: bool) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(
        responder=_rejecting("Chapter One", RequestRejectedError("deepseek HTTP 400", 400))
    )
    backup = MockProvider(responder=_rejecting("Chapter One", ProviderError("odd", 418)))
    fallback = (_runner(backup), "g") if with_fallback else None
    t = Translator(db, runner=_runner(primary), model="m", fallback=fallback)
    stats = t.translate_volume(vol)  # does not raise
    ch1, ch2 = repo.list_chapters(conn, vol)
    assert stats.segments_failed == len(repo.list_segments(conn, chapter_id=ch1.id))
    done = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, chapter_id=ch2.id)])
    assert len(done) == len(repo.list_segments(conn, chapter_id=ch2.id))


def _outage(kind: str) -> LLMError:
    return TransientError("HTTP 503") if kind == "transient" else RateLimitError("HTTP 429")


@pytest.mark.parametrize("kind", ["transient", "rate_limit"])
def test_exhausted_retries_fail_the_scene_and_the_run_goes_on(tmp_path: Path, kind: str) -> None:
    # A 5xx/timeout/429 that outlives the runner's retries used to escape _call_once and drop
    # the rest of the chapter without recording which lines failed.
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter One", _outage(kind)))
    stats = Translator(db, runner=_runner(primary), model="m").translate_volume(vol)  # no raise
    ch1, ch2 = repo.list_chapters(conn, vol)
    seg_ids = [s.id for s in repo.list_segments(conn, chapter_id=ch1.id)]
    assert stats.segments_failed == len(seg_ids)  # every scene of the chapter, not just one
    rows = conn.execute("SELECT segment_id FROM translation_attempt WHERE valid = 0").fetchall()
    assert {r[0] for r in rows} == set(seg_ids)  # the inbox knows which lines to retry
    done = repo.get_translations(conn, [s.id for s in repo.list_segments(conn, chapter_id=ch2.id)])
    assert len(done) == len(repo.list_segments(conn, chapter_id=ch2.id))


@pytest.mark.parametrize("kind", ["transient", "rate_limit"])
def test_exhausted_retries_skip_the_refusal_only_fallback(tmp_path: Path, kind: str) -> None:
    # The legacy `fallback` key is for refusals only (ADR-0008): an outage must not bill
    # another vendor for every scene. Route models are covered in test_model_route.py.
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter One", _outage(kind)))
    backup = MockProvider(responder=translator_responder)
    t = Translator(db, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"))
    stats = t.translate_volume(vol)
    assert backup.calls == []
    ch1 = repo.list_chapters(conn, vol)[0]
    assert stats.segments_failed == len(repo.list_segments(conn, chapter_id=ch1.id))
    assert stats.fallback_scenes == 0


def test_account_errors_stop_the_whole_run(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter", FatalProviderError("HTTP 402", 402)))
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"), concurrency=1
    )
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol)
    assert len(primary.calls) == 1  # no second chapter, no other scene
    assert backup.calls == []  # running out of credit is not a reason to pay someone else


def test_account_error_during_repair_also_stops_the_run(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise FatalProviderError("HTTP 402", 402)
        return "[1] <t9>broken"  # forces a repair round

    t = Translator(db, runner=_runner(MockProvider(responder=responder)), model="m", concurrency=1)
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol)


def _three_chapter_volume(tmp_path: Path) -> tuple[Path, int]:
    chapters = [
        Chapter(f"c{i}.xhtml", f"Chapter {name}", f"<h1>Chapter {name}</h1><p>Body {i}.</p>")
        for i, name in enumerate(("One", "Two", "Three"), start=1)
    ]
    db = tmp_path / "state.db"
    vol = import_epub(
        connect(db), build_epub(tmp_path / "3.epub", chapters), books_dir=tmp_path / "b", series="S"
    )
    return db, vol


def test_primary_rejecting_everything_stops_instead_of_billing_the_fallback(tmp_path: Path) -> None:
    # A wrong Gemini key answers 400, not 401: without a breaker every scene would go to fallback.
    db, vol = _three_chapter_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter", RequestRejectedError("HTTP 400", 400)))
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"), concurrency=1
    )
    with pytest.raises(FatalProviderError, match="từ chối mọi yêu cầu"):
        t.translate_volume(vol)


def test_plain_provider_error_fails_the_scene_and_fatal_fallback_stops(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter One", ProviderError("odd", 418)))
    stats = Translator(db, runner=_runner(primary), model="m").translate_volume(vol)
    ch1 = repo.list_chapters(conn, vol)[0]
    assert stats.segments_failed == len(repo.list_segments(conn, chapter_id=ch1.id))

    db2, _c, vol2 = fixture_volume(tmp_path / "b")
    primary = MockProvider(
        responder=_rejecting("Chapter One", RequestRejectedError("HTTP 400", 400))
    )
    backup = MockProvider(responder=_rejecting("Chapter One", FatalProviderError("402", 402)))
    t = Translator(db2, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"))
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol2)


def test_lines_accepted_before_an_account_error_are_kept(tmp_path: Path) -> None:
    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise FatalProviderError("HTTP 402", 402)
        return translator_responder(request).replace(f"VI·{_LONG[2]}", "")

    t = Translator(db, runner=_runner(MockProvider(responder=responder)), model="m")
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol)
    conn = connect(db)
    segs = repo.list_segments(conn, volume_id=vol)
    assert len(repo.get_translations(conn, [s.id for s in segs])) == 2  # [1] and [2] were paid for


def test_fallback_scenes_counts_scenes_not_batches(tmp_path: Path) -> None:
    db, vol = _long_volume(tmp_path)
    primary = MockProvider([RefusalError("no")] * 10)
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db,
        runner=_runner(primary),
        model="m",
        fallback=(_runner(backup), "g"),
        max_output_tokens=100,  # forces several batches in the one scene
    )
    stats = t.translate_volume(vol)
    assert len(backup.calls) > 1 and stats.fallback_scenes == 1


@pytest.mark.parametrize("kind", ["budget", "missing_key"])
def test_budget_and_missing_key_abort_pool_and_repair(tmp_path: Path, kind: str) -> None:
    from yomiflow.infra.llm.errors import BudgetExceededError, MissingAPIKeyError

    err: Exception = (
        BudgetExceededError("over budget") if kind == "budget" else MissingAPIKeyError("no key")
    )
    err_cls = type(err)

    # _run_chapters sets self._abort immediately.
    db, _conn, vol = fixture_volume(tmp_path / f"pool-{kind}")
    mock = MockProvider(responder=_rejecting("Chapter", err))
    t = Translator(db, runner=_runner(mock), model="m")
    with pytest.raises(err_cls):
        t.translate_volume(vol)
    assert t._abort.is_set()

    # Repair loop does not swallow BudgetExceededError or MissingAPIKeyError under LLMError.
    db2, vol2 = _long_volume(tmp_path / f"repair-{kind}")

    def repair_fail(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise err
        return translator_responder(request).replace(f"VI·{_LONG[2]}", "")

    t2 = Translator(db2, runner=_runner(MockProvider(responder=repair_fail)), model="m")
    with pytest.raises(err_cls):
        t2.translate_volume(vol2)
    assert t2._abort.is_set()


def test_second_repair_round_sees_the_latest_answer(tmp_path: Path) -> None:
    # Round 2 used to re-send the original reply, so the model never saw its own first fix.
    db, vol = _long_volume(tmp_path)
    repairs: list[LLMRequest] = []

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        if user.startswith("Viết lại"):
            repairs.append(request)
            if len(repairs) == 1:
                return "[2] <t7>sửa lần một"
        reply = translator_responder(request)
        return reply.replace(f"VI·{_LONG[1]}", "<t9>hỏng") if user.startswith("Cảnh") else reply

    _translator(db, MockProvider(responder=responder)).translate_volume(vol)
    assert len(repairs) == 2
    assistant = [m.content for m in repairs[1].messages if m.role == "assistant"]
    assert assistant[-1] == "[2] <t7>sửa lần một"


def test_bible_retranslation_finds_scenes_by_utterance_notes(tmp_path: Path) -> None:
    # A speaker never named in the text is still recorded in the notes ⟦n#k|sp>to⟧.
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.characters.append(Character(id="kaz", code="kz", name="Haruto", status="confirmed"))
    save_bible(conn, 1, bible)
    _translator(db, mock).translate_volume(vol)
    ch2 = repo.list_chapters(conn, vol)[1]
    seg = repo.list_segments(conn, chapter_id=ch2.id)[0]
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    repo.write_machine_translation(
        conn,
        segment_id=seg.id,
        text=tr.text,
        origin="llm",
        model="m",
        cache_key=None,
        notes=f"⟦{seg.ordinal}#1|kz>{bible.characters[0].code}⟧",
    )
    stats = _translator(db, mock).retranslate_for_bible(vol, {"kaz"})
    assert stats.scenes == 1


def test_progress_never_passes_the_scenes_being_redone(tmp_path: Path) -> None:
    # Replayed scenes used to be counted, so "cảnh 4/1" and fractions above 1 were reported.
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _translator(db, mock).translate_volume(vol)
    ch1 = repo.list_chapters(conn, vol)[0]
    last = repo.list_scenes(conn, ch1.id)[-1]
    seen: list[tuple[float, str]] = []
    t = _translator(db, mock, progress=lambda f, m: seen.append((f, m)))
    t.retranslate_scene(last.id)
    assert seen and seen[-1] == (1.0, "cảnh 1/1")
    assert all(f <= 1.0 for f, _ in seen)


def test_progress_counts_scenes_redone_because_they_never_finished(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    ch1 = repo.list_chapters(conn, vol)[0]
    first, *_, last = repo.list_scenes(conn, ch1.id)
    seg_first = {s.ordinal for s in repo.list_segments(conn, scene_id=first.id)}

    def failing_first(request: LLMRequest) -> str:
        wanted = request.messages[-1].content.splitlines()[0]
        if (
            any(f"[{n}]" in wanted for n in seg_first)
            and "Chapter One" in request.messages[1].content
        ):
            raise RefusalError("no")
        return translator_responder(request)

    _translator(db, MockProvider(responder=failing_first)).translate_volume(vol)
    seen: list[str] = []
    t = _translator(
        db, MockProvider(responder=translator_responder), progress=lambda _f, m: seen.append(m)
    )
    t.retranslate_scene(last.id)
    assert seen[-1] == "cảnh 2/2"  # the earlier unfinished scene was translated too


def test_notes_with_unknown_or_group_codes_are_ignored(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.characters.append(Character(id="kaz", code="kz", name="Haruto", status="confirmed"))
    save_bible(conn, 1, bible)
    _translator(db, mock).translate_volume(vol)
    ch2 = repo.list_chapters(conn, vol)[1]
    seg = repo.list_segments(conn, chapter_id=ch2.id)[0]
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    rin = bible.characters[0].code
    notes = f"⟦{seg.ordinal}#1|?>*group⟧ ⟦{seg.ordinal}#2|{rin}>self⟧ ⟦{seg.ordinal}#3|{rin}>kz⟧"
    repo.write_machine_translation(
        conn, segment_id=seg.id, text=tr.text, origin="llm", model="m", cache_key=None, notes=notes
    )
    # kz only ever appears as the listener
    assert _translator(db, mock).retranslate_for_bible(vol, {"kaz"}).scenes == 1


def test_merged_code_still_finds_scenes_for_bible_retranslation(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.characters.append(
        Character(id="kaz", code="kz", name="Haruto", old_codes=["yu"], status="confirmed")
    )
    save_bible(conn, 1, bible)
    _translator(db, mock).translate_volume(vol)
    ch2 = repo.list_chapters(conn, vol)[1]
    seg = repo.list_segments(conn, chapter_id=ch2.id)[0]
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    repo.write_machine_translation(
        conn,
        segment_id=seg.id,
        text=tr.text,
        origin="llm",
        model="m",
        cache_key=None,
        notes=f"⟦{seg.ordinal}#1|yu>{bible.characters[0].code}⟧",
    )
    assert _translator(db, mock).retranslate_for_bible(vol, {"kaz"}).scenes == 1


def test_resume_translates_only_the_lines_still_missing(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    victim = next(s for s in repo.list_segments(conn, volume_id=vol) if s.ordinal > 1)

    def drops_victim(req: LLMRequest) -> str:
        lines = translator_responder(req).splitlines()
        return "\n".join(ln for ln in lines if not ln.startswith(f"[{victim.ordinal}] "))

    _translator(db, MockProvider(responder=drops_victim)).translate_volume(vol)
    scene_ids = [s.id for s in repo.list_segments(conn, scene_id=victim.scene_id)]
    before = repo.get_translations(conn, scene_ids)
    assert victim.id not in before and len(before) == len(scene_ids) - 1

    asked: list[str] = []

    def spy(req: LLMRequest) -> str:
        asked.append(req.messages[-1].content.splitlines()[0])
        return translator_responder(req)

    _translator(db, MockProvider(responder=spy)).translate_volume(vol)
    # Ordinals restart per chapter, so every chapter lost its line [n]: one ask each, for it only.
    assert asked and all(a.endswith(f"Dịch các đoạn: [{victim.ordinal}]") for a in asked)
    after = repo.get_translations(conn, scene_ids)
    assert victim.id in after
    assert all(after[i].updated_at == t.updated_at for i, t in before.items())  # untouched


def test_native_windows_known_at_and_selective_cache(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "v.db"
    conn = connect(db)
    body = (
        "<p>Aster met Beryl at the station.</p><p>Aster waved at Beryl.</p>"
        "<p>Aster followed Beryl home.</p>"
    )
    vol = import_epub(
        conn,
        build_epub(tmp_path / "a.epub", [Chapter("a.xhtml", "A", body)]),
        books_dir=tmp_path / "books",
    )
    series = repo.get_volume(conn, vol).series_id
    bible = load_bible(conn, series)
    bible.characters = [Character(id=n, code=n[0], name=n) for n in ("Aster", "Beryl", "Outside")]
    bible.edges = [
        Edge(src="Aster", dst="Beryl", self_term="tôi", other_term="cô"),
        Edge(
            src="Aster",
            dst="Beryl",
            self_term="anh",
            other_term="em",
            anchor=Anchor(segment=2),
            evidence=["Aster followed Beryl home."],
        ),
    ]
    save_bible(conn, series, bible)
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock, core_v2=True).translate_volume(vol)
    assert not stats.segments_failed and len(mock.calls) == 2
    first, last = [call.messages[1].content for call in mock.calls]
    assert "tôi / cô" in first and "anh / em" not in first and "followed" not in first
    assert "anh / em" in last and "tôi / cô" not in last
    assert all("Outside" not in m.content for c in mock.calls for m in c.messages)
    assert mock.calls[0].messages[0] == mock.calls[1].messages[0]
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    repo.clear_machine_translations(conn, segment_ids=ids)
    bible.edges[1].other_term = "bạn"
    save_bible(conn, series, bible)
    stats = _translator(db, mock, core_v2=True).translate_volume(vol)
    assert stats.segments_cached == 2 and len(mock.calls) == 3
    assert "anh / bạn" in mock.calls[-1].messages[1].content


@pytest.mark.parametrize("cut", [True, False])
@pytest.mark.parametrize("indent", ["", "　"])
def test_native_repairs_only_uncertain_lines(tmp_path: Path, cut: bool, indent: str) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "v.db"
    conn = connect(db)
    vol = import_epub(
        conn,
        build_epub(
            tmp_path / "a.epub",
            [Chapter("a.xhtml", "A", "<p>A stone fell.</p><p>A door opened.</p>")],
        ),
        books_dir=tmp_path / "books",
    )
    attempts = []

    def answer(req: LLMRequest) -> str:
        attempts.append(req.messages[-1].content)
        if len(attempts) == 1:
            if cut:
                raise TruncatedError("cut", partial_text=f"[1] Một viên đá rơi.\n{indent}[2] Một")
            return f"[1] Một viên đá rơi.\n[2] Cánh cửa đóng.\n{indent}[2] Cánh cửa mở."
        return "[2] Một cánh cửa mở."

    stats = _translator(db, MockProvider(responder=answer), core_v2=True).translate_volume(vol)
    assert stats.segments_written == 2 and not stats.segments_failed
    assert len(attempts) == 2 and "[1]" not in attempts[1] and "[2]" in attempts[1]


def test_native_locked_resume_and_parallel_order(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db, conn, vol = fixture_volume(tmp_path)
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    repo.set_human_translation(conn, segment_id=ids[0], text="Bản người đọc giữ.")
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock, core_v2=True).translate_volume(vol)
    assert not stats.segments_failed and stats.segments_locked == 1
    assert repo.get_translations(conn, ids)[ids[0]].text == "Bản người đọc giữ."
    resumed = _translator(db, MockProvider(), core_v2=True).translate_volume(vol)
    assert resumed.scenes_reused == 5
    repo.clear_machine_translations(conn, segment_ids=ids)
    serial = Translator(
        db, runner=_runner(MockProvider()), model="mock-model", core_v2=True, concurrency=1
    )
    assert serial.translate_volume(vol).segments_cached == len(ids) - 1


def test_native_ja_matches_alias_but_not_future_or_outsider(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "j.db"
    conn = connect(db)
    body = "<p>青空と白雲は歩いた。</p><hr/><p>遠山は門を開けた。</p>"
    vol = import_epub(
        conn,
        build_epub(tmp_path / "j.epub", [Chapter("a.xhtml", "A", body)]),
        books_dir=tmp_path / "books",
        source_lang="ja",
    )
    series = repo.get_volume(conn, vol).series_id
    bible = load_bible(conn, series)
    bible.characters = [
        Character(id="blue", name="青空"),
        Character(id="white", name="雲", aliases=["白雲"]),
        Character(id="far", name="遠山"),
    ]
    bible.edges = [
        Edge(src="blue", dst="white", self_term="ta", other_term="ngươi"),
        Edge(src="white", dst="blue", self_term="tôi", other_term="chị", anchor=Anchor(volume=2)),
    ]
    save_bible(conn, series, bible)
    mock = MockProvider(responder=translator_responder)
    _translator(db, mock, core_v2=True).translate_volume(vol)
    first = mock.calls[0].messages[1].content
    assert "ta / ngươi" in first and "tôi / chị" not in first and "遠山" not in first


def test_native_bold_numbers_need_no_reminder(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "v.db"
    conn = connect(db)
    vol = import_epub(
        conn,
        build_epub(tmp_path / "a.epub", [Chapter("a.xhtml", "A", "<p>A stone fell.</p>")]),
        books_dir=tmp_path / "books",
    )
    mock = MockProvider(["- **[1]** Một viên đá rơi."])
    stats = _translator(db, mock, core_v2=True).translate_volume(vol)
    assert stats.segments_written == 1 and len(mock.calls) == 1


def test_native_identical_chapter_in_another_volume_is_not_a_hit(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "series.db"
    conn = connect(db)
    mock = MockProvider(responder=translator_responder)
    for n in (1, 2):
        epub = build_epub(
            tmp_path / f"book{n}.epub",
            [
                Chapter("a.xhtml", "A", "<p>A stone fell.</p>"),
                Chapter("b.xhtml", "B", f"<p>Book {n}.</p>"),
            ],
        )
        vol = import_epub(conn, epub, books_dir=tmp_path / "books", series="series", volume=n)
        first = repo.list_chapters(conn, vol)[0]
        stats = _translator(db, mock, core_v2=True).translate_volume(vol, chapter_ids=[first.id])
        assert stats.segments_written == 1 and stats.segments_cached == 0
    assert len(mock.calls) == 2


def test_helium_extends_only_exact_prior_turns(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "a.db"
    conn = connect(db)
    vol = import_epub(
        conn,
        build_epub(
            tmp_path / "a.epub",
            [
                Chapter("a.xhtml", "A", "<p>A stone fell.</p><hr/><p>A bell rang.</p>"),
                Chapter("b.xhtml", "B", "<p>A door opened.</p>"),
            ],
        ),
        books_dir=tmp_path / "books",
    )
    mock = MockProvider(["[1] Một viên đá rơi.", "[2] Chuông reo vang.", "[1] Một cánh cửa mở."])
    mock.name = "agy"
    stats = Translator(
        db, runner=_runner(mock), model="test", concurrency=1, core_v2=True
    ).translate_volume(vol)
    assert stats.segments_written == 3
    first, second, last = [c.messages for c in mock.calls]
    assert len(first) == len(last) == 2 and "bell" not in first[-1].content
    assert second[:-2] == first and second[-2].content == "[1] Một viên đá rơi."
    assert "bell" in second[-1].content and "stone" not in second[-1].content
    assert "bell" not in last[-1].content


def test_window_cache_distinguishes_identical_source_lines(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "repeat.db"
    conn = connect(db)
    body = "<p>Come along now.</p><p>Come along now.</p>"
    vol = import_epub(
        conn,
        build_epub(tmp_path / "r.epub", [Chapter("a.xhtml", "A", body)]),
        books_dir=tmp_path / "books",
    )
    mock = MockProvider(["[1] Đến đây nào cậu.\n[2] Đến đây nào anh."])
    _translator(db, mock, core_v2=True).translate_volume(vol)
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    repo.clear_machine_translations(conn, segment_ids=ids)
    stats = _translator(db, mock, core_v2=True).translate_volume(vol)
    assert stats.segments_cached == 2
    rows = repo.get_translations(conn, ids)
    assert [rows[i].text for i in ids] == ["Đến đây nào cậu.", "Đến đây nào anh."]


def test_native_cut_fallback_keeps_its_origin(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "cap.db"
    conn = connect(db)
    body = "<p>A stone fell.</p><p>A door opened.</p>"
    vol = import_epub(
        conn,
        build_epub(tmp_path / "r.epub", [Chapter("a.xhtml", "A", body)]),
        books_dir=tmp_path / "books",
    )
    primary = MockProvider([RefusalError("blocked"), "[2] Cánh cửa mở."])
    spare = MockProvider([TruncatedError("cut", partial_text="[1] Một viên đá rơi.\n[2] Cánh")])
    _translator(db, primary, core_v2=True, fallback=(_runner(spare), "spare")).translate_volume(vol)
    first = repo.list_segments(conn, volume_id=vol)[0].id
    tr = repo.get_translations(conn, [first])[first]
    assert (tr.origin, tr.model, tr.flag) == ("fallback", "spare", "fallback")


def test_helium_split_does_not_invent_previous_turn(tmp_path: Path) -> None:
    pytest.importorskip("yf_context")
    db = tmp_path / "cap.db"
    conn = connect(db)
    body = "<p>A stone fell.</p><p>A door opened.</p>"
    vol = import_epub(
        conn,
        build_epub(tmp_path / "r.epub", [Chapter("a.xhtml", "A", body)]),
        books_dir=tmp_path / "books",
    )
    mock = MockProvider([TruncatedError("cut"), "[1] Một viên đá rơi.", "[2] Cánh cửa mở."])
    mock.name = "agy"
    _translator(db, mock, core_v2=True).translate_volume(vol)
    assert len(mock.calls) == 3
    assert (
        len(mock.calls[-1].messages) == 2 and "door opened" in mock.calls[-1].messages[-1].content
    )


def test_helium_session_budget_counts_japanese_source_weight() -> None:
    from yomiflow.engines.translate.core_v2 import ChapterSession

    session = ChapterSession("ja")
    route = ("agy", "test", "off")
    # 40 Japanese characters alone cost 32 tokens. Treating them as English
    # would fit two windows in 50, continuing the same conversation.
    prefix, ask = session.prepare("rules", "森" * 40, "[1]", route, 50)
    session.accept(prefix, ask, "Rừng.")
    second, _ = session.prepare("rules", "空" * 40, "[2]", route, 50)
    assert [m.role for m in second] == ["system"]
