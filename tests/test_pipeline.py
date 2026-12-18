"""Phase 1 + Phase 2 + QA + export on a synthetic volume, all through MockProvider."""

import json
import sqlite3
import threading
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from yf_helpers import fixture_volume, translator_responder

import yomiflow.store.db as db_module
import yomiflow.translate.engine as engine_module
from yomiflow.bible.io import load_bible, save_bible
from yomiflow.bible.model import Bible
from yomiflow.epub.book import EpubBook, text_of
from yomiflow.llm.errors import LLMError, RefusalError
from yomiflow.llm.mock import EchoProvider, MockProvider
from yomiflow.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.llm.types import LLMRequest, Message
from yomiflow.prescan.phase1 import run_prescan
from yomiflow.project import export_volume
from yomiflow.qa.checks import forbidden_pronouns, run_qa, term_pattern, unresolved_issues
from yomiflow.store import repo
from yomiflow.translate.engine import Cancelled, RefineMode, Translator
from yomiflow.translate.parse import parse_output

NO_SLEEP = RetryPolicy(sleep=lambda _: None)


def _runner(mock: MockProvider) -> LLMRunner:
    return LLMRunner(mock, retry=NO_SLEEP)


def _translator(db: Path, mock: MockProvider, **kw: object) -> Translator:
    return Translator(db, runner=_runner(mock), model="mock-model", concurrency=2, **kw)  # type: ignore[arg-type]


def test_import_structure(tmp_path: Path) -> None:
    _, conn, vol = fixture_volume(tmp_path)
    chapters = repo.list_chapters(conn, vol)
    assert [c.title for c in chapters] == ["Chapter One", "Chapter Two"]
    assert [len(repo.list_scenes(conn, c.id)) for c in chapters] == [4, 1]
    segs = repo.list_segments(conn, chapter_id=chapters[0].id)
    assert [s.ordinal for s in segs] == list(range(1, 9))
    utts = repo.list_utterances(conn, [s.id for s in segs])
    assert len(utts) == 4


def test_prescan_builds_bible_and_checkpoints(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    bible = run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
    assert {c.name for c in bible.characters} == {"Rin", "Tomo"}
    rin = bible.character("Rin")
    assert rin is not None and rin.code
    assert bible.effective_edge("rin", "tomo", (1, 1, 1)).other_term == "cậu"  # type: ignore[union-attr]
    assert repo.get_volume(conn, vol).status == "prescanned"
    calls = len(mock.calls)  # cast + 2 maps + reduce
    assert calls == 4
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
    assert len(mock.calls) == calls + 1  # cast and maps came from checkpoints; only reduce reran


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
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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
    assert all(t.text.startswith("VI·") for t in texts.values() if "<t" in t.text)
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


def test_echo_provider_dry_run(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    echo = EchoProvider()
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
    Translator(db, runner=LLMRunner(EchoProvider()), model="echo").translate_volume(vol)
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
    from yomiflow import pipeline
    from yomiflow.config import Settings
    from yomiflow.store.db import connect

    settings = Settings(data_dir=tmp_path / "d")
    settings.ensure_dirs()
    epub = fixture_volume(tmp_path)[0].parent / "src.epub"
    with connect(settings.db_path) as c:
        from yomiflow.project import import_epub

        vol = import_epub(c, epub, books_dir=settings.books_dir, series="S")
    echo = EchoProvider()
    run_prescan(
        settings.db_path,
        vol,
        map_runner=LLMRunner(echo),
        map_model="echo",
        reduce_runner=LLMRunner(echo),
        reduce_model="echo",
    )
    assert pipeline.paid_stages(settings.all_on("echo"), vol) == ("translate",)
    assert "prescan_map" in pipeline.paid_stages(settings, vol)


def test_prescan_again_keeps_a_translated_volume_translated(tmp_path: Path) -> None:
    # Test report 2026-12-15: a second prescan put a [translated] volume back to [prescanned].
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    kw: dict[str, Any] = dict(
        map_runner=_runner(mock), map_model="m", reduce_runner=_runner(mock), reduce_model="r"
    )
    run_prescan(db, vol, **kw)
    _translator(db, mock).translate_volume(vol)
    assert repo.get_volume(conn, vol).status == "translated"
    run_prescan(db, vol, **kw)
    assert repo.get_volume(conn, vol).status == "translated"


def test_a_real_run_translates_what_a_dry_run_only_echoed(tmp_path: Path) -> None:
    # A dry run is a preview: its echoed English must not count as done for a paid run.
    db, conn, vol = fixture_volume(tmp_path)
    Translator(db, runner=LLMRunner(EchoProvider()), model="echo").translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    repo.set_human_translation(conn, segment_id=segs[0].id, text="Bản sửa tay")
    mock = MockProvider(responder=translator_responder)
    stats = _translator(db, mock).translate_volume(vol)
    assert mock.calls and stats.segments_written == len(segs) - 1
    trs = repo.get_translations(conn, [s.id for s in segs])
    assert trs[segs[0].id].text == "Bản sửa tay"
    assert {t.model for sid, t in trs.items() if sid != segs[0].id} == {"mock-model"}


def test_qa_catches_planted_errors(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
    segs = {s.plain_text: s for s in repo.list_segments(conn, volume_id=vol)}
    rin = segs["“Good morning,” said Rin. “Did you sleep well?”"]
    tomo = segs["“Not at all,” Tomo answered."]
    hall = segs["The guild hall smelled of bread."]
    river = segs["Night fell over the river."]

    def put(seg: repo.SegmentRow, text: str, notes: str = "") -> None:
        repo.write_machine_translation(
            conn, segment_id=seg.id, text=text, origin="llm", model="m", cache_key=None, notes=notes
        )

    bible = load_bible(conn, 1)
    bible.glossary[0].status = "pinned"
    save_bible(conn, 1, bible)
    code = {c.id: c.code for c in bible.characters}
    rn, tm = code["rin"], code["tomo"]
    # Rin→Tomo is tớ/cậu: "tao" is forbidden; pro-drop and third person are fine.
    put(
        rin,
        "“Chào buổi sáng,” Rin nói. “Tao hỏi mày ngủ ngon không?”",
        f"⟦{rin.ordinal}#1|{rn}>{tm}⟧ ⟦{rin.ordinal}#2|{rn}>{tm}⟧",
    )
    put(tomo, "“Chẳng ngon chút nào,” Tomo đáp.", f"⟦{tomo.ordinal}#1|{tm}>{rn}⟧")
    # Mostly translated with English left in: "english", not "echo" (that is a whole-line echo).
    put(hall, "Nơi này thơm mùi bánh mì and the house.")
    put(river, "Đêm đêm đêm đêm buông xuống dòng sông.")
    issues = run_qa(conn, vol)
    by_seg: dict[int, set[str]] = {}
    for i in issues:
        by_seg.setdefault(i.segment_id or 0, set()).add(i.code)
    assert "pronoun" in by_seg[rin.id]
    assert "pronoun" not in by_seg.get(tomo.id, set())
    assert {"english", "glossary"} <= by_seg[hall.id]
    assert "repeat" in by_seg[river.id]
    assert any(i.code == "untranslated" for i in issues)
    assert repo.list_qa_issues(conn, volume_id=vol)
    # "Bỏ qua" survives a QA rerun, full or per segment, until the translation changes
    repeat = next(i for i in repo.list_qa_issues(conn, volume_id=vol) if i.code == "repeat")
    repo.resolve_qa_issue(conn, repeat.id)
    run_qa(conn, vol)
    run_qa(conn, vol, segment_ids=[river.id])
    assert all(i.code != "repeat" for i in repo.list_qa_issues(conn, volume_id=vol))
    repo.clear_machine_translations(conn, segment_ids=[river.id])
    put(river, "Đêm đêm đêm đêm buông xuống dòng sông lạnh.")
    run_qa(conn, vol)
    assert any(i.code == "repeat" for i in repo.list_qa_issues(conn, volume_id=vol))


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        ("“Cậu ấy đi rồi, chúng ta về thôi.”", []),
        ("“Tao bảo rồi mà.”", ["tao"]),
        ("“Cô ta là bạn bè của tôi.”", []),
        ("“Đi thôi.”", []),
        # Seen in the first real run (benchmark book, vol. 1): not second-person address.
        ("“Chuyện này phải giữ kín giữa hai ta đấy!”", []),
        ("“Bọn mình vẫn là bạn mà, cậu biết đấy?”", []),
        ("“Tôi chỉ biết cậu ta qua mấy lần làm việc nhóm.”", []),
        ("“Tôi muốn làm bạn với cậu.”", []),
        ("“Tớ tới ngay.”", ["tớ"]),  # a real deviation is still caught
        ("“Bạn đi đâu đấy?”", ["bạn"]),
        ("“Tôi đi với bạn.”", ["bạn"]),  # "với bạn" is still address
        # Leaked romantic/kinship anh/em in peer dialogue are caught, while 3rd-person,
        # kinship nouns, compounds and proper-name titles stay quiet.
        ("“Để anh đưa em về nhé.”", ["anh", "em"]),
        ("“Em không sao đâu, anh đừng lo.”", ["em", "anh"]),
        ("“Sách của anh đâu rồi?”", ["anh"]),
        ("“Anh ơi, đợi đã!”", ["anh"]),
        ("“Anh, cậu đi đâu đấy?”", ["anh"]),  # comma splits vocative from "cậu"
        ("“Em cậu đi đâu đấy?”", []),  # no comma: possessive "your younger sibling"
        ("“Anh ấy là anh trai của tôi.”", []),
        ("“Em gái cậu học cùng đàn anh Tanaka à?”", []),
        ("“Hai anh em nhà đó đúng là anh hùng.”", []),
        ("“Cậu giỏi tiếng Anh thật đấy.”", []),
        ("“Trẻ em ở đây thích đọc truyện lắm.”", []),
        ("“Chị Yuki bảo làm anh khó lắm.”", []),
        # Expanded noun/colloquial "bạn" guards (seen on the benchmark chapter).
        ("“Cậu còn khối bạn khác để chơi mà.”", []),
        ("“Đây là lý do cậu không có bạn.”", []),
        ("“Khoe khéo ghê, ông bạn.”", []),
        # Peer slips the QA used to miss, and the words that only look like pronouns.
        ("“Cô định đi đâu?”", ["cô"]),
        ("“Mình đi trước nhé.”", ["mình"]),
        ("“Tui không biết.”", ["tui"]),
        ("“Ông đừng có đùa.”", ["ông"]),
        ("“Tôi cô đơn lắm.”", []),
        ("“Cô giáo gọi cậu kìa.”", []),
        ("“Lo việc của mình đi.”", []),
        ("“Tự mình làm đi.”", []),
        ("“Ông bà tôi ở quê.”", []),
        ("“Cô Aoyama đâu rồi?”", []),
        ("“Tụi mình đi thôi.”", []),
        ("“Thầy cô sẽ mắng đấy.”", []),
        ("“Cô y tá bảo thế.”", []),
        ("“Bà con hàng xóm biết hết.”", []),
        ("“Cậu nghĩ mình là ai?”", []),
        ("“Hai đứa mình thôi.”", []),
        ("“Trong lòng mình thấy lạ lắm.”", []),
        ("“Phải biết giữ mình chứ.”", []),
        ("“Lo cho mình trước đi.”", []),
        ("“Nhà mình ở gần đây.”", []),
        # Real run: after the speaker's own "tôi", a later "mình" is reflexive ("myself").
        ("“Tôi biết mình nấu ăn không giỏi nhất.”", []),
        ("“Mình biết tôi nấu ăn dở.”", ["mình"]),
    ],
)
def test_negative_pronoun_rule(utterance: str, expected: list[str]) -> None:
    assert forbidden_pronouns(utterance, "tôi", "cậu") == expected


def test_negative_pronoun_rule_for_kinship_edge() -> None:
    assert forbidden_pronouns("“Em chào anh ạ.”", "em", "anh") == []
    assert forbidden_pronouns("“Chị ơi, em làm xong rồi.”", "em", "anh") == ["chị"]
    assert forbidden_pronouns("“Cậu đi đâu thế?”", "em", "anh") == ["cậu"]


def test_parse_output_notes_and_continuations() -> None:
    out = parse_output("Here:\n[3] Một ⟦3#1|aq>kz|p=tao/mày⟧\n[3] trùng\n[4] Hai")
    assert out[3].text == "Một"
    assert out[3].notes[0].deviation == "tao/mày"
    assert out[4].text == "Hai"


def test_parse_output_keeps_a_paragraph_broken_before_its_second_utterance() -> None:
    reply = (
        "[5] “Đợi đã,” tôi nói.\n“Cậu định đi đâu?” ⟦5#1|a>b⟧ ⟦5#2|a>b⟧\n"
        "(ghi chú của model)\n[6] Không ai trả lời.\n(Hết cảnh)\n---"
    )
    out = parse_output(reply)
    assert out[5].text == "“Đợi đã,” tôi nói. “Cậu định đi đâu?”"
    assert [n.utterance for n in out[5].notes] == [1, 2]
    assert out[6].text == "Không ai trả lời."  # trailing remarks never reach the book


@pytest.mark.parametrize(
    "reply",
    [
        "[12] “Cậu định đi đâu?”\nSửa: cô → cậu theo bảng xưng hô.\n[13] Hết.",  # commentary
        "[12] “Cậu định đi đâu?”\nEN 13: Hello there\n[13] Hết.",  # echoed refine input
        "[12] “Cậu định đi đâu?”\n— Cảnh mới —\n[13] Hết.",  # echoed scene marker
        "[12] “Cậu định đi đâu?”\n“Vâng.”\n[14] Hết.",  # [13] lost its number
    ],
)
def test_parse_output_never_appends_unproven_lines(reply: str) -> None:
    assert parse_output(reply)[12].text == "“Cậu định đi đâu?”"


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
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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


def test_trailing_commentary_is_not_appended() -> None:
    out = parse_output("[1] Một.\n[2] Hai.\nGhi chú: đã dịch xong cảnh.")
    assert out[2].text == "Hai."
    joined = parse_output("[1] Đầu <t1>giữa\ncuối</t1>.")
    assert joined[1].text == "Đầu <t1>giữa cuối</t1>."


def test_map_facts_accept_common_key_spellings() -> None:
    from yomiflow.prescan.phase1 import MAP_SYSTEM, ChapterFacts

    facts = ChapterFacts.model_validate(
        {
            "interactions": [{"from": "Rin", "to": "Tomo", "segment": 3, "tone": "casual"}],
            "changes": [{"from": "Rin", "to": "Tomo", "segment": 9, "event": "first names"}],
            "facts": [{"name": "Rin", "text": "first-year student"}],
        }
    )
    assert (facts.interactions[0].speaker, facts.interactions[0].addressee) == ("Rin", "Tomo")
    assert (facts.changes[0].a, facts.facts[0].fact) == ("Rin", "first-year student")
    assert '"speaker"' in MAP_SYSTEM and '"addressee"' in MAP_SYSTEM  # the template names keys


def test_truncated_map_is_split_in_halves() -> None:
    from yomiflow.llm.errors import TruncatedError
    from yomiflow.llm.runtime import LLMRunner
    from yomiflow.prescan.phase1 import _map_text

    def responder(request: LLMRequest) -> str:
        user = request.messages[-1].content
        if "(part" not in user:
            raise TruncatedError("cut")
        name = "Rin" if "(part 1)" in user else "Tomo"
        return json.dumps({"present": [name, "Kazu"], "terms": [{"term": name + " town"}]})

    text = "\n".join(f"[{i}] line {i}" for i in range(1, 9))
    facts = _map_text(LLMRunner(MockProvider(responder=responder)), "m", "cast", "Ch 1", text)
    assert facts.present == ["Rin", "Kazu", "Tomo"]
    assert [t.term for t in facts.terms] == ["Rin town", "Tomo town"]


def test_reduce_tolerates_null_fields_and_drops_empty_edges() -> None:
    from yomiflow.prescan.phase1 import Reduced

    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Rin", "name_vi": None, "aliases": None}],
            "edges": [
                {"src": "Rin", "dst": "Tomo", "self_term": "tớ", "other_term": None},
                {"src": "Rin", "dst": "Tomo", "self_term": "tớ", "other_term": "cậu"},
            ],
        }
    )
    assert reduced.edges[0].other_term == ""
    assert reduced.characters[0].aliases == []


def test_truncated_scene_is_retried_in_halves_and_the_chapter_continues(tmp_path: Path) -> None:
    from yomiflow.llm.errors import TruncatedError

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


def test_reduce_edges_with_names_are_fixed_or_dropped() -> None:
    from yomiflow.bible.model import render_edges
    from yomiflow.llm.runtime import LLMRunner
    from yomiflow.prescan.phase1 import Reduced, fix_edges, reduced_to_bible

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Rin", "gender": "female", "descriptor": "first-year"},
                {"name": "Tomo", "gender": "male", "descriptor": "third-year"},
            ],
            "edges": [
                {"src": "Rin", "dst": "Tomo", "self_term": "tôi", "other_term": "Tomo-senpai"},
                {"src": "Tomo", "dst": "Rin", "self_term": "tôi", "other_term": "Rin-chan"},
                {"src": "Rin", "dst": "Tomo", "self_term": "em", "other_term": "anh"},  # repeat
                {
                    "src": "Tomo",
                    "dst": "Rin",
                    "self_term": "anh",
                    "other_term": "em",
                    "call_name": "Rin",
                    "chapter": 2,
                    "segment": 5,
                },
            ],
        }
    )
    fix = json.dumps(
        {
            "edges": [
                {
                    "src": "Rin",
                    "dst": "Tomo",
                    "self_term": "em",
                    "other_term": "anh",
                    "call_name": "Tomo-senpai",
                    "chapter": None,
                    "segment": None,
                }
            ]
        }
    )
    mock = MockProvider([fix])
    fixed = fix_edges(LLMRunner(mock), "m", reduced)
    assert "Rin-chan" in mock.calls[0].messages[-1].content  # only the bad edges are sent
    assert 'Rin", "self_term": "anh"' not in mock.calls[0].messages[-1].content
    bible = reduced_to_bible(fixed, series="S", volume=1)
    terms = [(e.self_term, e.other_term, e.call_name) for e in bible.edges]
    # Fixed edge kept with its name moved to call_name; the unfixed one is dropped.
    assert terms == [("em", "anh", "Tomo-senpai"), ("anh", "em", "Rin")]
    assert "gọi tên: Tomo-senpai" in render_edges(bible, bible.edges)


def test_large_scene_is_sent_in_batches_that_fit_the_output_budget(tmp_path: Path) -> None:
    # A scene whose estimated Vietnamese output exceeds max_output_tokens was always sent
    # whole, paid for a truncated reply, then split. Batches must fit from the first call.
    from epub_builder import Chapter, build_epub

    from yomiflow.llm.errors import TruncatedError
    from yomiflow.project import import_epub
    from yomiflow.store.db import connect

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
    from epub_builder import Chapter, build_epub

    from yomiflow.project import import_epub
    from yomiflow.store.db import connect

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
    from epub_builder import Chapter, build_epub

    from yomiflow.project import import_epub
    from yomiflow.store.db import connect

    body = "".join(f"<p>{t}</p>" for t in _LONG)
    epub = build_epub(tmp_path / "long.epub", [Chapter("c.xhtml", "Long", body)])
    db = tmp_path / "state.db"
    vol = import_epub(connect(db), epub, books_dir=tmp_path / "books", series="S")
    return db, vol


def _texts(db: Path, vol: int) -> list[str]:
    from yomiflow.store.db import connect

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
    from yomiflow.store.db import connect

    for mode in ("broken", "error"):
        db, vol = _long_volume(tmp_path / mode)

        def responder(request: LLMRequest, mode: str = mode) -> str:
            user = request.messages[-1].content
            if user.startswith("Viết lại"):
                if mode == "error":
                    raise RefusalError("no")
                return "[2] <t1>Tomo"  # invalid: placeholder that the source does not have
            return translator_responder(request).replace(f"VI·{_LONG[1]}", "Tomo cười.")

        stats = _translator(db, MockProvider(responder=responder)).translate_volume(vol)
        assert stats.segments_failed == 0, mode
        assert _texts(db, vol)[1] == "Tomo cười."
        # a soft-accepted line is not served from cache to later runs
        conn = connect(db)
        segs = repo.list_segments(conn, volume_id=vol)
        tr = repo.get_translations(conn, [segs[1].id])[segs[1].id]
        assert not tr.cache_key


def test_length_problem_thresholds() -> None:
    from yomiflow.translate.parse import MERGED, SHORT, length_problem

    src = "x" * 100
    assert length_problem(src, "y" * 44) == SHORT
    assert length_problem(src, "y" * 46) is None
    assert length_problem("x" * 79, "y") is None  # too short to judge
    # merged: the excess matches the missing next paragraph
    assert length_problem(src, "y" * 195, missing_next="z" * 100) == MERGED
    assert length_problem(src, "y" * 195) is None
    assert length_problem(src, "y" * 130, missing_next="z" * 100) is None
    # a short exclamation rendered longer is not a merge
    assert length_problem("Oh.", "Ồ, ra vậy.", missing_next="Yes.") is None
    # tags and entities do not count as text
    assert length_problem("<t1>" + src + "</t1>", "&amp;" + "y" * 50) is None
    assert length_problem("<t1/>", "y" * 100, missing_next="z") is None


def _narrating(request: LLMRequest) -> str:
    """translator_responder, but chapter maps name Tomo as the first-person narrator."""
    reply = translator_responder(request)
    if request.messages[0].content.startswith("TASK: map"):
        data = json.loads(reply)
        data["narrator"] = "Tomo"
        return json.dumps(data)
    return reply


def test_prescan_stores_chapter_narrators_and_keeps_reviewed_ones(tmp_path: Path) -> None:
    # The narrator per chapter from the map was only text for reduce; it must reach the bible.
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=_narrating)
    kw = {"map_model": "m", "reduce_model": "r"}
    bible = run_prescan(db, vol, map_runner=_runner(mock), reduce_runner=_runner(mock), **kw)  # type: ignore[arg-type]
    assert bible.narrator_at(1, 1) == "tomo" and bible.narrator_at(1, 2) == "tomo"
    assert all(p.status == "proposed" and p.scene == 0 for p in bible.pov)
    # a reviewed narrator survives a Phase 1 rerun; proposed ones are replaced, not duplicated
    bible.pov[0] = bible.pov[0].model_copy(update={"character": "rin", "status": "confirmed"})
    save_bible(conn, 1, bible)
    again = run_prescan(db, vol, map_runner=_runner(mock), reduce_runner=_runner(mock), **kw)  # type: ignore[arg-type]
    assert again.narrator_at(1, 1) == "rin" and again.narrator_at(1, 2) == "tomo"
    assert len(again.pov) == 2


def test_narrator_is_in_the_prompt_even_when_never_named(tmp_path: Path) -> None:
    from yomiflow.bible.model import Character, Edge, ScenePov

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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
    from yomiflow.bible.model import Character, ScenePov

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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
    from yomiflow.llm.errors import RequestRejectedError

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
    from yomiflow.llm.errors import ProviderError, RequestRejectedError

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
    from yomiflow.llm.errors import RateLimitError, TransientError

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
    from yomiflow.llm.errors import FatalProviderError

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
    from yomiflow.llm.errors import FatalProviderError

    db, _conn, vol = fixture_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise FatalProviderError("HTTP 402", 402)
        return "[1] <t9>broken"  # forces a repair round

    t = Translator(db, runner=_runner(MockProvider(responder=responder)), model="m", concurrency=1)
    with pytest.raises(FatalProviderError):
        t.translate_volume(vol)


def _three_chapter_volume(tmp_path: Path) -> tuple[Path, int]:
    from epub_builder import Chapter, build_epub

    from yomiflow.project import import_epub
    from yomiflow.store.db import connect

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
    from yomiflow.llm.errors import FatalProviderError, RequestRejectedError

    db, vol = _three_chapter_volume(tmp_path)
    primary = MockProvider(responder=_rejecting("Chapter", RequestRejectedError("HTTP 400", 400)))
    backup = MockProvider(responder=translator_responder)
    t = Translator(
        db, runner=_runner(primary), model="m", fallback=(_runner(backup), "g"), concurrency=1
    )
    with pytest.raises(FatalProviderError, match="từ chối mọi yêu cầu"):
        t.translate_volume(vol)


def test_plain_provider_error_fails_the_scene_and_fatal_fallback_stops(tmp_path: Path) -> None:
    from yomiflow.llm.errors import FatalProviderError, ProviderError, RequestRejectedError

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
    from yomiflow.llm.errors import FatalProviderError
    from yomiflow.store.db import connect

    db, vol = _long_volume(tmp_path)

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Viết lại"):
            raise FatalProviderError("HTTP 402", 402)
        return translator_responder(request).replace(f"VI·{_LONG[2]}", "<t9>x")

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
    from yomiflow.bible.model import Character

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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
    from yomiflow.bible.model import Character

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model="m",
        reduce_runner=_runner(mock),
        reduce_model="r",
    )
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


def _prescan(db: Path, vol: int, mock: MockProvider, map_model: str = "m") -> Bible:
    return run_prescan(
        db,
        vol,
        map_runner=_runner(mock),
        map_model=map_model,
        reduce_runner=_runner(mock),
        reduce_model="r",
    )


def test_one_failing_chapter_map_does_not_block_reduce(tmp_path: Path) -> None:
    # One map error used to propagate through pool.map and fail Phase 1 for the whole volume.
    from yomiflow.llm.errors import ProviderError

    db, conn, vol = fixture_volume(tmp_path)
    broken = {"on": True}

    def responder(request: LLMRequest) -> str:
        if (
            broken["on"]
            and request.messages[0].content.startswith("TASK: map")
            and "Chapter Two" in request.messages[-1].content
        ):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    mock = MockProvider(responder=responder)
    bible = _prescan(db, vol, mock)
    assert {c.name for c in bible.characters} == {"Rin", "Tomo"}
    assert repo.latest_event(conn, volume_id=vol, kind="prescan.map_failed") is not None
    # the next run only redoes the missing chapter's map
    broken["on"] = False
    before = len(mock.calls)
    _prescan(db, vol, mock)
    maps = [c for c in mock.calls[before:] if c.messages[0].content.startswith("TASK: map")]
    assert len(maps) == 1


def test_checkpoints_are_tied_to_prompt_version_and_model(tmp_path: Path) -> None:
    # A changed prompt or model used to reuse old map results.
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    n = len(mock.calls)
    _prescan(db, vol, mock)
    assert len(mock.calls) == n + 1  # same version and model: only reduce reruns
    _prescan(db, vol, mock, map_model="other")
    assert len(mock.calls) == n + 1 + n  # other map model: cast and maps rerun too


def test_reduce_asks_for_relation_facts_and_leaves_the_words_to_the_rules() -> None:
    # 2026-12-09: two prompt rounds (p1-v6, red-v2) could not make the model pick tôi/ông for a
    # bickering couple; red-v3 asks for facts only and xungho.toml turns them into words.
    from yomiflow.bible.xungho import AGES, BONDS, TONES
    from yomiflow.prescan import phase1

    system = phase1.REDUCE_SYSTEM
    assert system.startswith("TASK: reduce")
    assert '"relation"' in system
    for value in (*BONDS, *AGES, *TONES):
        assert value in system, value
    # The word conventions live in the rule table now, not in the prompt.
    assert "tôi/ông" not in system and "mặc định tớ/cậu" not in system
    check = system.split("Bước 4")[1]
    assert "-san" in check and "same" in check and "lovers" in check
    # An early prompt used the benchmark book's narrator as its example; spelled split so the
    # name itself does not ship in the tests.
    assert "nuku" + "mizu" not in system.casefold()
    # The edge-fix fallback still chooses words itself.
    assert "mặc định tớ/cậu" in phase1.EDGE_FIX_SYSTEM


def test_map_tones_can_say_what_reduce_needs() -> None:
    # Real red-v3 runs got bond/age right but tone "unknown" for bickering pairs: the map's
    # tone labels had no "teasing", so reduce never saw evidence of it (p1-v7).
    from yomiflow.prescan import phase1

    assert phase1.MAP_SYSTEM.startswith("TASK: map")
    shape = phase1.MAP_SYSTEM.split('"tone": "')[1].split('"')[0].split("|")
    assert {"teasing", "cold", "polite"} <= set(shape)
    assert "bicker" in phase1.MAP_SYSTEM
    assert phase1.PROMPT_VERSION == "p1-v7"


def _relation_reduced() -> dict[str, object]:
    return {
        "characters": [
            {"name": "Aoi", "gender": "female"},
            {"name": "Haru", "gender": "male"},
            {"name": "Rin", "gender": "female"},
            {"name": "Ken", "gender": "male"},
        ],
        "edges": [
            # rule wins over the model's habit
            {
                "src": "Aoi",
                "dst": "Haru",
                "self_term": "tôi",
                "other_term": "cậu",
                "relation": {"bond": "classmate", "age": "same", "tone": "warm"},
            },
            # a rule fixes terms the model got wrong (a name) or left empty
            {
                "src": "Haru",
                "dst": "Aoi",
                "self_term": "tôi",
                "other_term": "Aoi-chan",
                "relation": {"bond": "childhood_friend", "age": "same", "tone": "teasing"},
            },
            {
                "src": "Aoi",
                "dst": "Rin",
                "self_term": "",
                "other_term": "",
                "relation": {"bond": "senior_junior", "age": "younger", "tone": "polite"},
            },
            # no rule for a boss: the model's suggestion stays
            {
                "src": "Rin",
                "dst": "Haru",
                "self_term": "chị",
                "other_term": "em",
                "relation": {"bond": "work", "age": "older", "tone": "polite"},
            },
            # archaic register: the rule table has nothing for it yet
            {
                "src": "Ken",
                "dst": "Haru",
                "self_term": "ta",
                "other_term": "ngươi",
                "relation": {"bond": "stranger", "age": "same", "tone": "cold"},
            },
            # no facts at all (an old-style reply)
            {"src": "Haru", "dst": "Rin", "self_term": "em", "other_term": "chị"},
            # values outside the lists do not reject the paid reply
            {
                "src": "Haru",
                "dst": "Ken",
                "self_term": "tớ",
                "other_term": "cậu",
                "relation": {"bond": "bestie", "age": " Same ", "tone": None},
            },
        ],
    }


def test_reduce_relation_is_turned_into_terms_by_the_rule_table() -> None:
    from yomiflow.bible.xungho import Relation
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    bible = reduced_to_bible(Reduced.model_validate(_relation_reduced()), series="S", volume=1)
    got = {(e.src, e.dst): (e.self_term, e.other_term, e.terms_from) for e in bible.edges}
    assert got == {
        ("aoi", "haru"): ("tớ", "cậu", "rule:classmates"),
        ("haru", "aoi"): ("tôi", "bà", "rule:childhood_bicker_f"),
        ("aoi", "rin"): ("em", "chị", "rule:junior_to_f"),
        ("rin", "haru"): ("chị", "em", "llm"),
        ("ken", "haru"): ("ta", "ngươi", "llm"),
        ("haru", "rin"): ("em", "chị", "llm"),
        ("haru", "ken"): ("tớ", "cậu", "llm"),
    }
    by_pair = {e.pair(): e for e in bible.edges}
    assert by_pair[("aoi", "haru")].relation == Relation(bond="classmate", age="same", tone="warm")
    assert by_pair[("haru", "ken")].relation == Relation(age="same")  # unknown values dropped
    assert by_pair[("haru", "rin")].relation is None
    assert by_pair[("haru", "aoi")].call_name == "Aoi-chan"  # the name moves where names go


def test_reduce_keeps_the_models_pair_and_follows_the_address_style() -> None:
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    reduced = Reduced.model_validate(_relation_reduced())
    modern = {e.pair(): e for e in reduced_to_bible(reduced, series="S", volume=1).edges}
    # The rule's words win, but what the model said is kept for a later style switch.
    assert modern[("aoi", "haru")].suggested == ("tôi", "cậu")
    assert modern[("aoi", "rin")].suggested is None  # the model left the words to the rule
    assert modern[("rin", "haru")].suggested is None  # the model's words are the edge's
    classic = reduced_to_bible(reduced, series="S", volume=1, style="classic")
    assert classic.address_style == "classic"
    by_pair = {e.pair(): e for e in classic.edges}
    assert by_pair[("aoi", "haru")].terms_from == "rule:classic_peer_to_m"
    # No classic rule and no words: fix_edges (given the style) must ask; here it is dropped.
    assert ("aoi", "rin") not in by_pair


def test_reduce_uses_the_rules_it_is_given() -> None:
    from yomiflow.bible.xungho import Rule
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    mine = Rule(id="classmates", label="x", bond=["classmate"], terms=("mình", "cậu"))
    bible = reduced_to_bible(
        Reduced.model_validate(_relation_reduced()), series="S", volume=1, rules=[mine]
    )
    aoi = next(e for e in bible.edges if e.pair() == ("aoi", "haru"))
    assert (aoi.self_term, aoi.other_term, aoi.terms_from) == ("mình", "cậu", "rule:classmates")


def test_edges_no_rule_decides_are_repaired_not_dropped() -> None:
    # Review of red-v3: the prompt allows empty terms, but a pair no rule covers (a colleague,
    # a gendered rule with an unknown gender) then vanished from the bible without a word.
    from yomiflow.llm.runtime import LLMRunner
    from yomiflow.prescan.phase1 import Reduced, fix_edges, reduced_to_bible

    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Rin", "gender": "female"}, {"name": "Mo"}],
            "edges": [
                {"src": "Rin", "dst": "Mo", "relation": {"bond": "work", "age": "older"}},
                {"src": "Mo", "dst": "Rin", "relation": {"bond": "senior_junior", "age": "older"}},
            ],
        }
    )
    fix = json.dumps(
        {
            "edges": [
                {"src": "Rin", "dst": "Mo", "self_term": "chị", "other_term": "cậu"},
                {"src": "Mo", "dst": "Rin", "self_term": "tôi", "other_term": "chị"},
            ]
        }
    )
    mock = MockProvider([fix])
    bible = reduced_to_bible(fix_edges(LLMRunner(mock), "m", reduced), series="S", volume=1)
    assert len(mock.calls) == 1
    got = {e.pair(): (e.self_term, e.other_term, e.terms_from) for e in bible.edges}
    assert got == {("rin", "mo"): ("chị", "cậu", "llm"), ("mo", "rin"): ("tôi", "chị", "llm")}
    assert all(e.relation is not None for e in bible.edges)


def test_reduce_prompt_asks_for_master_servant_and_standing() -> None:
    from yomiflow.prescan import phase1

    assert phase1.REDUCE_SYSTEM.startswith("TASK: reduce")
    assert "master_servant" in phase1.REDUCE_SYSTEM
    assert "vai vế" in phase1.REDUCE_SYSTEM.casefold()
    assert phase1.REDUCE_VERSION == "red-v4"  # the version pin lives here since red-v4


def _senpai_bible(
    rel_ab: dict[str, str], rel_ba: dict[str, str], call_ab: str
) -> dict[tuple[str, str], tuple[str, str, Any]]:
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Tanaka", "gender": "male"},
                {"name": "Mori", "gender": "female"},
            ],
            # The model's own words are only a fallback for pairs no rule covers.
            "edges": [
                {
                    "src": "Tanaka",
                    "dst": "Mori",
                    "relation": rel_ab,
                    "call_name": call_ab,
                    "self_term": "tôi",
                    "other_term": "cô",
                },
                {
                    "src": "Mori",
                    "dst": "Tanaka",
                    "relation": rel_ba,
                    "call_name": "Tanaka-kun",
                    "self_term": "tôi",
                    "other_term": "cậu",
                },
            ],
        }
    )
    bible = reduced_to_bible(reduced, series="S", volume=1)
    return {(e.src, e.dst): (e.self_term, e.other_term, e.relation) for e in bible.edges}


@pytest.mark.parametrize("call", ["Mori-senpai", "Senpai", "Mori-sempai", "senpai"])
def test_senpai_in_the_call_name_decides_who_is_older(call: str) -> None:
    # Measured 2026-12-12: one flash reduce gave this pair friend/same (→ tớ/cậu) although he
    # calls her "Mori-senpai"; the editor then proposed chị/em 30 times and QA refused them.
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _senpai_bible(same, same, call)
    assert got[("tanaka", "mori")][:2] == ("em", "chị")
    assert got[("mori", "tanaka")][:2] == ("chị", "em")
    rel = got[("tanaka", "mori")][2]
    assert rel is not None and (rel.bond, rel.age) == ("friend", "younger")


def test_senpai_turns_a_classmate_bond_into_senior_junior() -> None:
    cls = {"bond": "classmate", "age": "same", "tone": "polite"}
    got = _senpai_bible(cls, cls, "Mori-senpai")
    rel_ab, rel_ba = got[("tanaka", "mori")][2], got[("mori", "tanaka")][2]
    assert rel_ab is not None and (rel_ab.bond, rel_ab.age) == ("senior_junior", "younger")
    assert rel_ba is not None and (rel_ba.bond, rel_ba.age) == ("senior_junior", "older")


@pytest.mark.parametrize(
    ("rel", "kept_age"),
    [
        ({"bond": "sibling", "age": "same", "tone": "warm"}, "same"),  # not a school honorific
        ({"bond": "teacher", "age": "same", "tone": "polite"}, "same"),
    ],
)
def test_senpai_leaves_family_and_teacher_bonds_alone(rel: dict[str, str], kept_age: str) -> None:
    got = _senpai_bible(rel, rel, "Senpai")
    r = got[("tanaka", "mori")][2]
    assert r is not None and r.age == kept_age


def test_a_lover_called_senpai_stays_a_lover() -> None:
    lovers = {"bond": "lovers", "age": "same", "tone": "warm"}
    got = _senpai_bible(lovers, lovers, "Senpai")
    r = got[("tanaka", "mori")][2]
    assert r is not None and (r.bond, r.age) == ("lovers", "younger")


def _cue_bible(
    rel: dict[str, str], call: str, genders: tuple[str, str] = ("female", "male")
) -> dict[tuple[str, str], Any]:
    """A (first gender) calls B ``call``; both directions start from ``rel``."""
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    reduced = Reduced.model_validate(
        {
            "characters": [
                {"name": "Aoi", "gender": genders[0]},
                {"name": "Haru", "gender": genders[1]},
            ],
            "edges": [
                {
                    "src": "Aoi",
                    "dst": "Haru",
                    "relation": rel,
                    "call_name": call,
                    "self_term": "tôi",
                    "other_term": "anh",
                },
                {
                    "src": "Haru",
                    "dst": "Aoi",
                    "relation": rel,
                    "call_name": "Aoi",
                    "self_term": "tôi",
                    "other_term": "cô",
                },
            ],
        }
    )
    return {e.pair(): e for e in reduced_to_bible(reduced, series="S", volume=1).edges}


def test_a_family_honorific_makes_the_speaker_younger_but_keeps_the_bond() -> None:
    # "Onii-sama" ends in -sama but is family: never master_servant.
    for call in ("Onii-sama", "Onii-chan", "Kaede-nee", "Aniki", "Big Brother"):
        got = _cue_bible({"bond": "sibling", "age": "same", "tone": "warm"}, call)
        ab, ba = got[("aoi", "haru")], got[("haru", "aoi")]
        assert (ab.relation.bond, ab.relation.age) == ("sibling", "younger"), call
        assert (ab.self_term, ab.other_term) == ("em", "anh"), call
        assert (ba.self_term, ba.other_term) == ("anh", "em"), call


def test_a_title_turns_a_stranger_into_master_and_servant() -> None:
    for call in ("My lord", "Your Highness", "Ojou-sama", "Goshujin-sama", "Young Master"):
        got = _cue_bible({"bond": "stranger", "age": "unknown", "tone": "polite"}, call)
        ab, ba = got[("aoi", "haru")], got[("haru", "aoi")]
        assert (ab.relation.bond, ab.relation.age) == ("master_servant", "younger"), call
        assert (ab.self_term, ab.other_term) == ("tôi", "ngài"), call
        assert ba.relation.age == "older", call


def test_a_title_between_friends_is_left_to_the_model() -> None:
    # Friends calling each other "milady" in jest: the bond the model saw stays.
    got = _cue_bible({"bond": "friend", "age": "same", "tone": "teasing"}, "Milady")
    assert got[("aoi", "haru")].relation.bond == "friend"
    assert got[("aoi", "haru")].doubt == ""


def test_plain_sama_is_not_a_cue() -> None:
    # A shop clerk's "Tanaka-sama" to a customer says nothing about masters.
    got = _cue_bible({"bond": "stranger", "age": "younger", "tone": "polite"}, "Tanaka-sama")
    assert got[("aoi", "haru")].relation.bond == "stranger"


def test_sensei_makes_the_speaker_younger() -> None:
    got = _cue_bible({"bond": "teacher", "age": "same", "tone": "polite"}, "Haru-sensei")
    assert (got[("aoi", "haru")].self_term, got[("aoi", "haru")].other_term) == ("em", "thầy")


def test_overriding_the_model_leaves_a_reason_to_review() -> None:
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _cue_bible(same, "Haru-senpai")
    for pair in (("aoi", "haru"), ("haru", "aoi")):
        assert "Haru-senpai" in got[pair].doubt, pair
    # When the model already agreed there is nothing to doubt.
    agreed = _cue_bible({"bond": "senior_junior", "age": "younger", "tone": "polite"}, "Senpai")
    assert agreed[("aoi", "haru")].doubt == ""


def test_a_name_that_merely_contains_senpai_is_not_an_honorific() -> None:
    same = {"bond": "friend", "age": "same", "tone": "unknown"}
    got = _senpai_bible(same, same, "Senpaiko")
    assert got[("tanaka", "mori")][:2] == ("tớ", "cậu")


def test_an_anchored_call_name_change_inherits_the_pairs_relation() -> None:
    # "relation nếu đổi theo": a later edge that only changes the name has no facts and no words.
    from yomiflow.prescan.phase1 import Reduced, reduced_to_bible

    rel = {"bond": "classmate", "age": "same", "tone": "warm"}
    reduced = Reduced.model_validate(
        {
            "characters": [{"name": "Aoi", "gender": "female"}, {"name": "Haru", "gender": "male"}],
            "edges": [
                {"src": "Aoi", "dst": "Haru", "relation": rel, "call_name": "Sato-kun"},
                {"src": "Aoi", "dst": "Haru", "call_name": "Haru", "chapter": 4, "segment": 2},
            ],
        }
    )
    bible = reduced_to_bible(reduced, series="S", volume=1)
    names = [(e.call_name, e.self_term, e.other_term, e.anchor_key()) for e in bible.edges]
    assert names == [("Sato-kun", "tớ", "cậu", (0, 0, 0)), ("Haru", "tớ", "cậu", (1, 4, 2))]


@pytest.mark.parametrize(
    ("raw", "bond"),
    [
        ("classmate", "classmate"),  # a bare string: the bond
        ({"bond": ["classmate"], "age": 1}, "classmate"),  # a list, a number
        (["classmate"], None),  # nothing usable: no relation
        (None, None),
    ],
)
def test_odd_relation_shapes_do_not_reject_the_reply(raw: object, bond: str | None) -> None:
    from yomiflow.prescan.phase1 import ReducedEdge

    edge = ReducedEdge.model_validate({"src": "A", "dst": "B", "relation": raw})
    assert (edge.relation.relation().bond if edge.relation else None) == bond


def test_fix_edges_skips_edges_a_rule_will_decide() -> None:
    # Paying to repair a name in other_term is wasted when the rule replaces the terms anyway.
    from yomiflow.llm.runtime import LLMRunner
    from yomiflow.prescan.phase1 import Reduced, fix_edges

    reduced = Reduced.model_validate(_relation_reduced())
    mock = MockProvider([])
    assert fix_edges(LLMRunner(mock), "m", reduced) == reduced
    assert mock.calls == []


def test_a_broken_user_rule_file_stops_phase1_before_any_call(tmp_path: Path) -> None:
    from epub_builder import Chapter, build_epub

    from yomiflow import services
    from yomiflow.bible.xungho import RulesError
    from yomiflow.config import Settings, config_dir
    from yomiflow.project import import_epub
    from yomiflow.store.db import connect

    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", "<p>Hi.</p>")], title="B")
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S", volume=1)
    config_dir().mkdir(parents=True, exist_ok=True)
    (config_dir() / "xungho.toml").write_text("not toml [", encoding="utf-8")
    with pytest.raises(RulesError):
        services.prescan(settings, vid)
    assert conn.execute("SELECT COUNT(*) FROM llm_call").fetchone()[0] == 0


def test_reduce_version_is_recorded_but_does_not_drop_map_checkpoints(tmp_path: Path) -> None:
    from yomiflow.prescan import phase1

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    n = len(mock.calls)
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["reduce_version"] == phase1.REDUCE_VERSION
    _prescan(db, vol, mock)
    assert len(mock.calls) == n + 1  # only reduce reruns: its version is not a checkpoint key


def test_rerunning_phase1_replaces_this_volumes_proposals(tmp_path: Path) -> None:
    # A rerun used to stack edges with different anchors instead of replacing them.
    db, conn, vol = fixture_volume(tmp_path)
    runs = {"n": 0}

    def responder(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if request.messages[0].content.startswith("TASK: reduce"):
            runs["n"] += 1
            data = json.loads(reply)
            data["edges"][0]["chapter"] = runs["n"]  # a different anchor every run
            data["edges"][0]["segment"] = 2
            return json.dumps(data)
        return reply

    mock = MockProvider(responder=responder)
    first = _prescan(db, vol, mock)
    second = _prescan(db, vol, mock)
    assert len(second.edges) == len(first.edges)
    assert sorted(e.anchor_key() for e in second.edges) != sorted(
        e.anchor_key() for e in first.edges
    )
    # a reviewed edge from an earlier run stays
    bible = load_bible(conn, 1)
    bible.edges[0].status = "confirmed"
    reviewed = bible.edges[0].anchor_key()
    save_bible(conn, 1, bible)
    third = _prescan(db, vol, mock)
    assert reviewed in {e.anchor_key() for e in third.edges}


def test_address_changes_across_chapters_become_anchor_hints() -> None:
    # The map already records how each pair addresses each other per chapter.
    from yomiflow.prescan.phase1 import (
        CastList,
        ChapterFacts,
        Interaction,
        _aggregate,
        address_shifts,
    )

    def said(seg: int, address: str) -> Interaction:
        return Interaction(speaker="Rin", addressee="Tomo", segment=seg, address=address)

    maps = {
        1: ChapterFacts(interactions=[said(3, "Tomo-san"), said(9, "Tomo-san")]),
        2: ChapterFacts(interactions=[said(5, "Tomo"), said(7, "Tomo")]),
        3: ChapterFacts(interactions=[said(2, "Tomo")]),
        4: ChapterFacts(interactions=[said(4, "Tomo-kun")]),  # a one-off: no lasting shift
        5: ChapterFacts(interactions=[said(1, "Tomo")]),
    }
    shifts = address_shifts(maps)
    assert shifts == ['ch2#5: Rin → Tomo gọi "Tomo" (trước: "Tomo-san")']
    digest = _aggregate(CastList(), maps)
    assert "# Detected address changes" in digest and shifts[0] in digest


def test_failed_map_is_reported_and_does_not_shrink_the_bible(tmp_path: Path) -> None:
    from yomiflow.llm.errors import ProviderError

    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    before = _prescan(db, vol, mock)

    # a rerun under a new map model where chapter two's map fails
    def responder(request: LLMRequest) -> str:
        if (
            request.messages[0].content.startswith("TASK: map")
            and "Chapter Two" in request.messages[-1].content
        ):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    after = _prescan(db, vol, MockProvider(responder=responder), map_model="other")
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    assert done is not None and done["map_failed"] == [2]
    assert len(after.edges) >= len(before.edges)  # the partial run replaced nothing


def test_account_errors_during_map_stop_phase1(tmp_path: Path) -> None:
    from yomiflow.llm.errors import FatalProviderError, ProviderError

    db, _conn, vol = fixture_volume(tmp_path)

    def fatal(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            raise FatalProviderError("402", 402)
        return translator_responder(request)

    with pytest.raises(FatalProviderError):
        _prescan(db, vol, MockProvider(responder=fatal))

    def broken(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            raise ProviderError("odd", 418)
        return translator_responder(request)

    # Every chapter failed: the first chapter's own error, so the app keeps its kind and code.
    with pytest.raises(ProviderError, match="odd") as raised:
        _prescan(db, vol, MockProvider(responder=broken), map_model="x")
    assert raised.value.status == 418


def test_rerun_keeps_one_proposal_against_a_reviewed_edge(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    terms = {"self": "tớ"}

    def responder(request: LLMRequest) -> str:
        reply = translator_responder(request)
        if request.messages[0].content.startswith("TASK: reduce"):
            data = json.loads(reply)
            data["edges"][0]["self_term"] = terms["self"]
            return json.dumps(data)
        return reply

    mock = MockProvider(responder=responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    bible.edges[0].status = "confirmed"
    save_bible(conn, 1, bible)
    terms["self"] = "mình"
    _prescan(db, vol, mock)
    terms["self"] = "tôi"
    third = _prescan(db, vol, mock)
    assert len(third.proposals) == 1 and third.proposals[0].self_term == "tôi"


def test_merged_code_still_finds_scenes_for_bible_retranslation(tmp_path: Path) -> None:
    from yomiflow.bible.model import Character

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


def test_merge_bibles_never_reissues_a_merged_code() -> None:
    from yomiflow.bible.model import Character, merge_bibles

    series = Bible(
        series="S", characters=[Character(id="haruto", code="ha", name="Haruto", old_codes=["yu"])]
    )
    fresh = Bible(series="S", characters=[Character(id="yuki", code="yu", name="Yuki")])
    merged = merge_bibles(series, fresh, volume=2)
    yuki = merged.by_id("yuki")
    assert yuki is not None and yuki.code not in {"yu", "ha"}
    assert merged.character("yu") is merged.by_id("haruto")


def test_pronoun_fix_sends_one_targeted_request_per_scene(tmp_path: Path) -> None:
    # Redo only the flagged lines, with the QA message as the instruction.
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    _translator(db, mock).translate_volume(vol)
    bible = load_bible(conn, 1)
    code = {c.id: c.code for c in bible.characters}
    rn, tm = code["rin"], code["tomo"]
    segs = {s.plain_text: s for s in repo.list_segments(conn, volume_id=vol)}
    rin = segs["“Good morning,” said Rin. “Did you sleep well?”"]
    tomo = segs["“Not at all,” Tomo answered."]
    for seg, text in (
        (rin, "“Chào,” Rin nói. “Mày ngủ ngon không?”"),
        (tomo, "“Tao chẳng ngủ,” Tomo đáp."),
    ):
        repo.write_machine_translation(
            conn,
            segment_id=seg.id,
            text=text,
            origin="llm",
            model="m",
            cache_key=None,
            notes=f"⟦{seg.ordinal}#1|{rn if seg is rin else tm}>{tm if seg is rin else rn}⟧",
        )
    repo.set_human_translation(conn, segment_id=tomo.id, text="“Tao chẳng ngủ,” Tomo đáp.")
    problems = {rin.id: ["rn→tm: dùng “mày” nhưng bảng xưng hô là tớ/cậu"], tomo.id: ["x"]}
    fixed = f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?” ⟦{rin.ordinal}#1|{rn}>{tm}⟧"

    def responder(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith("Sửa xưng hô"):
            return fixed
        raise AssertionError("no scene may be translated again")

    fix_mock = MockProvider(responder=responder)
    stats = _translator(db, fix_mock).fix_pronouns(vol, problems)
    assert len(fix_mock.calls) == 1
    request = fix_mock.calls[0].messages[-1].content
    assert f"[{rin.ordinal}]" in request and "tớ/cậu" in request
    assert f"[{tomo.ordinal}]" not in request  # hand-locked: never sent
    # the session history before the fix is the replayed chapter, not a new translation
    assert any(m.role == "assistant" and "VI·" in m.content for m in fix_mock.calls[0].messages)
    trs = repo.get_translations(conn, [rin.id, tomo.id])
    assert trs[rin.id].text == "“Chào,” Rin nói. “Cậu ngủ ngon không?”"
    assert trs[tomo.id].text == "“Tao chẳng ngủ,” Tomo đáp." and trs[tomo.id].human_locked
    assert stats.segments_written == 1
    turn = repo.get_scene_turns(conn, [rin.scene_id])[rin.scene_id]
    # The turn stays as sent, so later replays hit the provider's cache (ADR-0005).
    assert "Cậu ngủ ngon" not in turn.response


@pytest.mark.parametrize("session_cap", [None, 1])
def test_fix_then_review_replay_the_bytes_the_translation_sent(
    tmp_path: Path, session_cap: int | None
) -> None:
    """DeepSeek serves from cache only the prefix it was sent before. A fixed or reviewed scene
    must not change the history later scenes replay, nor the previous-part tail of the next
    session (cap 1: every scene is a part); measured 2026-12-12, the fix pass missed 18%."""
    db, conn, vol = fixture_volume(tmp_path)
    sent: list[LLMRequest] = []

    def spy(req: LLMRequest) -> str:
        sent.append(req)
        return translator_responder(req)

    mock = MockProvider(responder=spy)
    _prescan(db, vol, mock)
    sent.clear()
    kw: dict[str, object] = {} if session_cap is None else {"session_cap": session_cap}
    _translator(db, mock, **kw).translate_volume(vol)
    translated = {(r.messages[1].content, r.messages[-1].content): r.messages for r in sent}

    def sent_for(messages: tuple[Message, ...]) -> tuple[Message, ...]:
        return translated[(messages[1].content, messages[-1].content)]

    first_line: dict[int, repo.SegmentRow] = {}
    for s in repo.list_segments(conn, volume_id=vol):
        first_line.setdefault(s.scene_id, s)

    def fixer(req: LLMRequest) -> str:
        # Redo the asked line from the answer shown just before the ask, a little longer.
        n = req.messages[-1].content.split("[", 1)[1].split("]", 1)[0]
        line = next(x for x in req.messages[-2].content.splitlines() if x.startswith(f"[{n}] "))
        return f"[{n}] À, {line.split('] ', 1)[1]}"

    fix = MockProvider(responder=fixer)
    _translator(db, fix, **kw).fix_pronouns(vol, {s.id: ["x"] for s in first_line.values()})
    assert len(fix.calls) == len(first_line) >= 2
    for call in fix.calls:
        assert call.messages[:-2] == sent_for(call.messages[:-2])
    fixed = repo.get_translations(conn, [s.id for s in first_line.values()])
    assert len(fixed) == len(first_line) and all("À," in t.text for t in fixed.values())

    reviewed: list[LLMRequest] = []

    def reviewer(req: LLMRequest) -> str:
        reviewed.append(req)
        return "OK"

    _translator(db, MockProvider(responder=reviewer), **kw).refine_volume(vol, mode="session")
    assert reviewed
    for req in reviewed:
        assert req.messages[:-2] == sent_for(req.messages[:-2])
        # ...but the scene under review is shown as the book has it now, fix included.
        assert "À," in req.messages[-2].content


def test_previous_tail_keeps_hand_edits_and_falls_back_to_translations(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    tr = _translator(db, mock, session_cap=1)
    tr.translate_volume(vol)
    scene = repo.list_scenes(conn, repo.list_chapters(conn, vol)[0].id)[0]
    first, *_, last = repo.list_segments(conn, scene_id=scene.id)
    sent = {n: vi for n, _en, vi in tr._previous_tail(conn, [scene])}
    # A machine fix stays out of the tail (the prefix is what the provider cached)...
    repo.write_machine_translation(
        conn, segment_id=first.id, text="Bản máy sửa.", origin="llm", model="m", cache_key=None
    )
    # ...but the user's own edit carries over to the next part.
    repo.set_human_translation(conn, segment_id=last.id, text="Bản sửa tay.")
    tail = {n: vi for n, _en, vi in tr._previous_tail(conn, [scene])}
    assert tail[first.ordinal] == sent[first.ordinal] and tail[last.ordinal] == "Bản sửa tay."
    # A scene with no stored turn reads its translations.
    repo.delete_scene_turns(conn, [scene.id])
    tail = {n: vi for n, _en, vi in tr._previous_tail(conn, [scene])}
    assert tail[first.ordinal] == "Bản máy sửa."


def _flagged(tmp_path: Path) -> tuple[Path, sqlite3.Connection, int, repo.SegmentRow, str]:
    """A translated fixture volume with Rin's greeting using a forbidden pronoun."""
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    _translator(db, mock).translate_volume(vol)
    code = {c.id: c.code for c in load_bible(conn, 1).characters}
    rin = next(
        s
        for s in repo.list_segments(conn, volume_id=vol)
        if s.plain_text.startswith("“Good morning")
    )
    pair = f"{code['rin']}>{code['tomo']}"
    notes = f"⟦{rin.ordinal}#1|{pair}⟧ ⟦{rin.ordinal}#2|{pair}⟧"
    repo.write_machine_translation(
        conn,
        segment_id=rin.id,
        text="“Chào,” Rin nói. “Mày ngủ ngon không?”",
        origin="llm",
        model="m",
        cache_key=None,
        notes=notes,
    )
    return db, conn, vol, rin, notes


def test_pronoun_fix_keeps_notes_the_reply_left_out_and_lists_utterances(tmp_path: Path) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    fix = MockProvider(
        responder=lambda _r: f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"
    )
    _translator(db, fix).fix_pronouns(vol, {rin.id: ["dùng “mày”"]})
    assert f"{rin.ordinal}#1" in fix.calls[0].messages[-1].content  # utterance ids are asked for
    tr = repo.get_translations(conn, [rin.id])[rin.id]
    assert "Cậu" in tr.text and tr.notes == notes  # QA can still check the fixed line


def test_rejected_fix_is_counted_and_budget_stops_the_run(tmp_path: Path) -> None:
    from yomiflow.llm.errors import BudgetExceededError

    db, conn, vol, rin, _notes = _flagged(tmp_path)
    broken = MockProvider(responder=lambda _r: f"[{rin.ordinal}] <t9>hỏng")
    stats = _translator(db, broken).fix_pronouns(vol, {rin.id: ["x"]})
    assert stats.segments_failed == 1 and stats.segments_written == 0
    assert "Mày" in repo.get_translations(conn, [rin.id])[rin.id].text  # old text kept

    def over(_r: LLMRequest) -> str:
        raise BudgetExceededError("cap")

    with pytest.raises(BudgetExceededError):
        _translator(db, MockProvider(responder=over)).fix_pronouns(vol, {rin.id: ["x"]})


def test_address_shifts_compare_the_name_called_not_the_commentary() -> None:
    # Real map data (benchmark book): `address` is prose with tone, e.g. "calls him 'Sensei', dry".
    # Comparing whole strings flagged 19 shifts, most of them only a change of tone.
    from yomiflow.prescan.phase1 import ChapterFacts, Interaction, address_shifts

    def said(seg: int, address: str) -> Interaction:
        return Interaction(speaker="Hina", addressee="Nishi", segment=seg, address=address)

    maps = {
        1: ChapterFacts(interactions=[said(4, "calls him 'Nishimura', polite")]),
        2: ChapterFacts(interactions=[said(2, "calls him 'Nishimura', casual, uses 'boku'")]),
        3: ChapterFacts(interactions=[said(6, "calls him 'Nishin', casual")]),
        4: ChapterFacts(interactions=[said(1, "calls him 'Nishin'")]),
        5: ChapterFacts(interactions=[said(3, "calls him nothing, scolding")]),
        6: ChapterFacts(interactions=[said(5, "calls him 'Nishin', flirty")]),
    }
    shifts = address_shifts(maps)
    assert shifts == ['ch3#6: Hina → Nishi gọi "Nishin" (trước: "Nishimura")']


def test_call_name_change_with_same_pronouns_keeps_its_anchor() -> None:
    # Measured on the benchmark book: Hina says "Nishimura" then "Nishin" with the same tôi/cậu. The
    # merge treated the later edge as a duplicate and every anchor was lost (0 of 16).
    from yomiflow.bible.model import Anchor, Character, Edge, merge_bibles

    def bible(*edges: Edge) -> Bible:
        chars = [Character(id="le", name="Hina"), Character(id="nu", name="Nishi")]
        return Bible(series="S", characters=chars, edges=list(edges))

    base = Edge(src="le", dst="nu", self_term="tôi", other_term="cậu", call_name="Nishimura")
    shift = base.model_copy(update={"call_name": "Nishin", "anchor": Anchor(chapter=5, segment=77)})
    same = shift.model_copy(update={"anchor": Anchor(chapter=7, segment=3)})  # still "Nishin"
    merged = merge_bibles(Bible(series="S"), bible(base, shift, same), volume=1)
    assert [(e.call_name, e.anchor_key()) for e in merged.edges] == [
        ("Nishimura", (0, 0, 0)),
        ("Nishin", (1, 5, 77)),
    ]
    again = merge_bibles(merged, bible(base, shift, same), volume=1)  # a rerun adds nothing
    assert len(again.edges) == 2


def test_normalize_quotes_and_unbalanced_quote_qa(tmp_path: Path) -> None:
    from yomiflow.translate.parse import normalize_quotes

    assert normalize_quotes("“Hi.”", '"Chào."') == "“Chào.”"
    assert normalize_quotes("“Hi.”", '"Chào" và "Tạm biệt"') == "“Chào” và “Tạm biệt”"
    assert normalize_quotes("“Hi.”", '"Thiếu ngoặc đóng') == '"Thiếu ngoặc đóng'
    assert normalize_quotes('"ASCII"', '"Giữ nguyên"') == '"Giữ nguyên"'

    _db, conn, vol = fixture_volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    # Find a segment with curly quotes in source; give it an unbalanced curly quote in VI.
    quoted = next(s for s in segs if "“" in s.plain_text and "”" in s.plain_text)
    repo.write_machine_translation(
        conn, segment_id=quoted.id, text="“Thiếu ngoặc đóng", origin="llm", model="m", cache_key=""
    )
    issues = run_qa(conn, vol, segment_ids=[quoted.id])
    assert any(i.code == "quotes" for i in issues)


def test_echoed_source_is_an_echo_error_not_an_english_warning(tmp_path: Path) -> None:
    _db, conn, vol = fixture_volume(tmp_path)
    segs = [s for s in repo.list_segments(conn, volume_id=vol) if len(s.plain_text) >= 20]
    echoed, partial, locked = segs[0], segs[1], segs[2]
    # The model returned the English line unchanged: an untranslated line, not "a few leftovers".
    repo.write_machine_translation(
        conn, segment_id=echoed.id, text=echoed.source_text, origin="llm", model="m", cache_key=""
    )
    repo.write_machine_translation(
        conn,
        segment_id=partial.id,
        text="Buổi sáng ở thị trấn nhỏ yên ắng, the town was of quiet.",
        origin="llm",
        model="m",
        cache_key="",
    )
    repo.set_human_translation(conn, segment_id=locked.id, text=locked.plain_text)
    by_seg: dict[int, set[str]] = {}
    for i in run_qa(conn, vol, segment_ids=[echoed.id, partial.id, locked.id]):
        if i.segment_id is not None:
            by_seg.setdefault(i.segment_id, set()).add(i.code)
    assert "echo" in by_seg[echoed.id] and "english" not in by_seg[echoed.id]
    assert "echo" not in by_seg.get(partial.id, set())
    assert "echo" not in by_seg.get(locked.id, set())  # the user's own wording is not judged


def test_refine_volume_updates_diff_respects_locks_and_checkpoints(tmp_path: Path) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    locked_seg = next(s for s in segs if s.scene_id == rin.scene_id and s.id != rin.id)
    repo.set_human_translation(conn, segment_id=locked_seg.id, text="Bản sửa tay bất khả xâm phạm")

    calls = 0

    def editor(req: LLMRequest) -> str:
        nonlocal calls
        calls += 1
        assert req.messages[0].content.startswith("TASK: refine")
        # Locked segment must never be sent to the editor or overwritten.
        assert "Bản sửa tay bất khả xâm phạm" not in req.messages[-1].content
        if "Mày ngủ ngon" in req.messages[-1].content:
            return (
                f'[{rin.ordinal}] VI: "Chào," Rin nói. "Cậu ngủ ngon không?"\n'
                f"[{locked_seg.ordinal}] Ghi đè thử"
            )
        return "OK"

    stats = _translator(db, MockProvider(responder=editor)).refine_volume(vol)
    assert calls >= 1
    assert stats.segments_written == 1 and stats.segments_failed == 0 and stats.segments_locked == 1
    trs = repo.get_translations(conn, [rin.id, locked_seg.id])
    # Echoed "VI:" label stripped, straight quotes normalized to curly ones.
    assert trs[rin.id].text == "“Chào,” Rin nói. “Cậu ngủ ngon không?”"
    assert trs[rin.id].notes  # old utterance notes kept when editor omits them
    assert trs[locked_seg.id].text == "Bản sửa tay bất khả xâm phạm"

    # Second run reuses checkpointed scenes with 0 calls unless force=True.
    before = calls
    stats2 = _translator(db, MockProvider(responder=editor)).refine_volume(vol)
    assert calls == before and stats2.scenes_reused >= 1

    # Invalid placeholder edit is rejected without overwriting the good text.
    def broken(_req: LLMRequest) -> str:
        return f"[{rin.ordinal}] <t99>thẻ lạ</t99>"

    stats3 = _translator(db, MockProvider(responder=broken)).refine_volume(
        vol, chapter_ids=[rin.chapter_id], force=True
    )
    assert stats3.segments_failed == 1 and stats3.segments_written == 0
    assert (
        repo.get_translations(conn, [rin.id])[rin.id].text
        == "“Chào,” Rin nói. “Cậu ngủ ngon không?”"
    )


@pytest.mark.parametrize(
    ("vi", "expected"),
    [
        # Both scorers' top technical error: a drop-cap split glued two words in the book.
        ("<t1>“Anh</t1><t2>tự hào</t2> lắm", "<t1>“Anh</t1> <t2>tự hào</t2> lắm"),
        ("tôi<t1>nói</t1>", "tôi <t1>nói</t1>"),
        ("<t1>T</t1><t2>ôi đi</t2>", "<t1>T</t1><t2>ôi đi</t2>"),  # one-letter drop cap: one word
        ("Tôi <t1>nghĩ</t1> vậy.", "Tôi <t1>nghĩ</t1> vậy."),
        ('"Chào," Rin nói.', "“Chào,” Rin nói."),  # straight quotes from older translations
    ],
)
def test_polish_fixes_glued_words_and_straight_quotes(vi: str, expected: str) -> None:
    from yomiflow.translate.parse import polish

    assert polish("<t1>“I</t1><t2>’M</t2> “so”", vi) == expected


def test_glossary_binds_only_reviewed_terms_and_skips_identity_entries() -> None:
    from yomiflow.bible.model import Bible, GlossaryEntry, render_glossary

    bible = Bible(series="S")
    bible.glossary = [
        GlossaryEntry(source="Seiran High", target="Cao trung Seiran", status="confirmed"),
        GlossaryEntry(source="family restaurant", target="nhà hàng gia đình"),
        GlossaryEntry(source="Aoyama", target="Aoyama"),
    ]
    out = render_glossary(bible)
    head, hints = out.split("Gợi ý")
    assert "Seiran High" in head and "family restaurant" in hints
    assert "Aoyama" not in out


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


def test_session_review_replays_the_cached_session_and_fixes_only_flagged_lines(
    tmp_path: Path,
) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)
    original = {sid: t.response for sid, t in repo.get_scene_turns(conn, [rin.scene_id]).items()}
    asked: list[LLMRequest] = []

    def reviewer(req: LLMRequest) -> str:
        asked.append(req)
        ask = req.messages[-1].content
        assert ask.startswith("Soát lại cảnh vừa dịch:")
        # Same prefix as the translation session: system prompt, chapter, "Đã đọc."
        assert req.messages[0].content.startswith("TASK: translate")
        assert req.messages[2].content == "Đã đọc."
        if f"- [{rin.ordinal}]: [pronoun]" in ask:  # open QA warnings ride along as hints
            return f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"
        return "OK"

    run_qa(conn, vol)
    stats = _translator(db, MockProvider(responder=reviewer)).refine_volume(vol, mode="session")
    assert asked and stats.segments_written == 1 and stats.segments_failed == 0
    assert repo.get_translations(conn, [rin.id])[rin.id].text.endswith("“Cậu ngủ ngon không?”")
    # The stored turn stays as sent: the next replay hits the provider's cache.
    turn = repo.get_scene_turns(conn, [rin.scene_id])[rin.scene_id]
    assert turn.response == original[rin.scene_id]
    # Checkpointed: a second run asks nothing.
    n = len(asked)
    _translator(db, MockProvider(responder=reviewer)).refine_volume(vol, mode="session")
    assert len(asked) == n


@pytest.mark.parametrize("mode", ["editor", "session"])
def test_refine_checkpoint_follows_the_scene_draft_not_the_bible(
    tmp_path: Path, mode: RefineMode
) -> None:
    from yomiflow.bible.model import GlossaryEntry

    db, conn, vol, rin, notes = _flagged(tmp_path)
    asked: list[str] = []

    def ok(req: LLMRequest) -> str:
        asked.append(req.messages[-1].content)
        return "OK"

    _translator(db, MockProvider(responder=ok)).refine_volume(vol, mode=mode)
    assert asked
    # A glossary edit changes the bible digest but not any draft: nothing to re-refine.
    bible = load_bible(conn, 1)
    bible.glossary.append(GlossaryEntry(source="family restaurant", target="nhà hàng gia đình"))
    save_bible(conn, 1, bible)
    asked.clear()
    _translator(db, MockProvider(responder=ok)).refine_volume(vol, mode=mode)
    assert asked == []
    # A re-translated scene is refined again, and only that scene.
    repo.write_machine_translation(
        conn,
        segment_id=rin.id,
        text="“Chào,” Rin nói. “Cậu ngủ có ngon không?”",
        origin="llm",
        model="m",
        cache_key=None,
        notes=notes,
    )
    _translator(db, MockProvider(responder=ok)).refine_volume(vol, mode=mode)
    assert len(asked) == 1
    if mode == "editor":
        assert "Cậu ngủ có ngon" in asked[0]


@pytest.mark.parametrize("mode", ["editor", "session"])
def test_refine_progress_counts_checkpointed_scenes_against_the_total(
    tmp_path: Path, mode: RefineMode
) -> None:
    db, _conn, vol, _rin, _notes = _flagged(tmp_path)
    _translator(db, MockProvider(responder=lambda _r: "OK")).refine_volume(vol, mode=mode)
    seen: list[str] = []

    def progress(_p: float, msg: str) -> None:
        seen.append(msg)

    _translator(db, MockProvider(), progress=progress).refine_volume(vol, mode=mode)
    assert seen == [f"cảnh {i}/5" for i in range(1, 6)]


def test_refine_closes_every_connection_it_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # sqlite3's own `with conn:` only commits: each refined scene left its connection (and the
    # database file handle, which Windows will not let go) open until garbage collection.
    db, _conn, vol, _rin, _notes = _flagged(tmp_path)
    real = db_module.connect
    opened: list[sqlite3.Connection] = []

    def tracking(path: Path | str) -> sqlite3.Connection:
        conn = real(path)
        opened.append(conn)
        return conn

    monkeypatch.setattr(db_module, "connect", tracking)
    monkeypatch.setattr(engine_module, "connect", tracking)
    _translator(db, MockProvider(responder=lambda _r: "OK")).refine_volume(vol, mode="editor")
    assert len(opened) > 1
    still_open = 0
    for conn in opened:
        try:
            conn.execute("SELECT 1")
            still_open += 1
        except sqlite3.ProgrammingError:
            pass  # closed
    assert still_open == 0


def test_refine_rejects_a_new_pronoun_warning(tmp_path: Path) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    good = "“Chào,” Rin nói. “Cậu ngủ ngon không?”"
    repo.write_machine_translation(
        conn, segment_id=rin.id, text=good, origin="llm", model="m", cache_key=None, notes=notes
    )
    bad = f"[{rin.ordinal}] “Chào,” Rin nói. “Mày ngủ ngon không?”"
    stats = _translator(db, MockProvider(responder=lambda _r: bad)).refine_volume(
        vol, chapter_ids=[rin.chapter_id]
    )
    assert stats.segments_written == 0 and stats.segments_failed == 1
    assert repo.get_translations(conn, [rin.id])[rin.id].text == good


@pytest.mark.parametrize("renote", [False, True])
def test_refine_rejects_a_pronoun_slip_that_trades_places_with_a_fix(
    tmp_path: Path, renote: bool
) -> None:
    # Benchmark ch.3 #132: the self-review fixed one utterance's pronoun but broke another's; the
    # warning count stayed at one, so the guard let a line that contradicts the bible through.
    # ``renote``: the reply also re-assigns utterance 1 to Tomo so that "Tôi" looks right.
    db, conn, vol, rin, _notes = _flagged(tmp_path)  # draft: utterance 2 says "Mày"
    draft = repo.get_translations(conn, [rin.id])[rin.id].text
    code = {c.id: c.code for c in load_bible(conn, 1).characters}
    notes = (
        f" ⟦{rin.ordinal}#1|{code['tomo']}>{code['rin']}⟧"
        f" ⟦{rin.ordinal}#2|{code['rin']}>{code['tomo']}⟧"
        if renote
        else ""
    )
    swapped = f"[{rin.ordinal}] “Tôi chào,” Rin nói. “Cậu ngủ ngon không?”{notes}"
    stats = _translator(db, MockProvider(responder=lambda _r: swapped)).refine_volume(
        vol, chapter_ids=[rin.chapter_id]
    )
    assert stats.segments_written == 0 and stats.segments_failed == 1
    assert repo.get_translations(conn, [rin.id])[rin.id].text == draft


def test_refine_prompts_allow_unresolved_without_the_read_first_pass() -> None:
    from yomiflow.bible.model import Bible
    from yomiflow.translate import prompt

    system = prompt.refine_system_prompt(Bible(series="S"))
    review = prompt.self_review_request([3], {})
    for text in (system, review):
        assert "? [n] lý do" in text
        # rev-v3 "read the Vietnamese first, try to disprove" lost the blind A/B (2026-12-10).
        assert "chỉ đọc bản tiếng Việt" not in text
    assert system.startswith("TASK: refine")
    assert prompt.REFINE_PROMPT_VERSION == "ref-v5" and prompt.REVIEW_VERSION == "rev-v4"


def test_parse_unresolved_lines_never_reach_the_book() -> None:
    from yomiflow.translate.parse import parse_output, parse_unresolved

    reply = "[2] <t1>Mở thẻ\n? [2] nghi đảo nghĩa “kept away”\n?[5]  không rõ ai nói\n? [x] rác"
    assert parse_unresolved(reply) == {2: "nghi đảo nghĩa “kept away”", 5: "không rõ ai nói"}
    assert parse_output(reply)[2].text == "<t1>Mở thẻ"  # the open tag must not swallow it
    assert 5 not in parse_output(reply)
    # Decorated doubts between the halves of a broken line must not glue them into the book.
    fullwidth = chr(0xFF1F) + " [3] nghi"
    for doubt in ("- ? [3] nghi", "**? [3]** nghi", fullwidth, "* ?[3]: nghi"):
        assert parse_unresolved(doubt) == {3: "nghi"}
        assert parse_output(f"[2] <t1>a\n{doubt}\nb</t1>")[2].text == "<t1>a"


@pytest.mark.parametrize("mode", ["editor", "session"])
def test_refine_unresolved_goes_to_the_qa_inbox_until_the_line_changes(
    tmp_path: Path, mode: RefineMode
) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    reason = "nghi nhầm người nghe"

    def doubtful(req: LLMRequest) -> str:
        if f"- [{rin.ordinal}]: [pronoun]" not in req.messages[-1].content:
            return "OK"
        return f"? [{rin.ordinal}] {reason}"

    def doubts() -> list[tuple[int | None, str]]:
        """Open refine doubts in the QA inbox after a fresh QA run."""
        run_qa(conn, vol)
        return [
            (i.segment_id, i.message)
            for i in repo.list_qa_issues(conn, volume_id=vol)
            if i.code == "refine_unresolved"
        ]

    run_qa(conn, vol)
    _translator(db, MockProvider(responder=doubtful)).refine_volume(vol, mode=mode)
    first = [(rin.id, "Biên tập nghi ngờ nhưng chưa sửa: nghi nhầm người nghe")]
    assert doubts() == first
    assert doubts() == first  # a QA rerun keeps it
    # Scoped QA keeps it for that line only.
    scoped = run_qa(conn, vol, segment_ids=[rin.id])
    assert [i.segment_id for i in scoped if i.code == "refine_unresolved"] == [rin.id]
    # A re-worded doubt on the same text keeps the first wording, so a dismissal holds.
    reason = "không rõ ai nói"
    _translator(db, MockProvider(responder=doubtful)).refine_volume(vol, mode=mode, force=True)
    assert doubts() == first
    issue = next(
        i for i in repo.list_qa_issues(conn, volume_id=vol) if i.code == "refine_unresolved"
    )
    repo.resolve_qa_issue(conn, issue.id)
    assert doubts() == []
    # A later pass that reads the same text without doubting it retires the doubt.
    _translator(db, MockProvider(responder=lambda _r: "OK")).refine_volume(
        vol, mode=mode, force=True
    )
    trs = repo.get_translations(conn, [rin.id])
    assert unresolved_issues(conn, vol, trs) == []
    # A fresh doubt, then a new text for the line retires it.
    reason = "chơi chữ khó"
    _translator(db, MockProvider(responder=doubtful)).refine_volume(vol, mode=mode, force=True)
    assert doubts() == [(rin.id, "Biên tập nghi ngờ nhưng chưa sửa: chơi chữ khó")]
    repo.write_machine_translation(
        conn,
        segment_id=rin.id,
        text="“Chào,” Rin nói. “Cậu ngủ có ngon không?”",
        origin="llm",
        model="m",
        cache_key=None,
        notes=notes,
    )
    assert doubts() == []


def test_refine_prompt_has_no_vi_label() -> None:
    from yomiflow.bible.model import Bible
    from yomiflow.translate.prompt import refine_scene_request

    req = refine_scene_request(
        title="Ch", scene_no=1, bible=Bible(series="S"), edges=[], narrator=None,
        items=[(3, "“Hi.”", "“Chào.”", "")],
    )  # fmt: skip
    assert "VI:" not in req
    assert "EN 3: “Hi.”\n[3] “Chào.”" in req


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("“Chào. Cậu ngủ ngon không?”", "utterances"),  # two utterances merged into one
        ("Chào, Rin nói. Cậu ngủ ngon không?", "utterances"),  # quote marks lost
        ("“Chào,” Rin nói. “Cậu ngủ ngon không?", "quotes"),  # closing quote lost
    ],
)
def test_refine_rejects_edits_worse_than_the_draft(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, reply: str, reason: str
) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)
    draft = repo.get_translations(conn, [rin.id])[rin.id].text
    editor = MockProvider(responder=lambda _r: f"[{rin.ordinal}] {reply}")
    stats = _translator(db, editor).refine_volume(vol, chapter_ids=[rin.chapter_id])
    assert stats.segments_written == 0 and stats.segments_failed >= 1
    assert repo.get_translations(conn, [rin.id])[rin.id].text == draft
    rejected = [r.getMessage() for r in caplog.records if "QA kém hơn bản nháp" in r.getMessage()]
    assert rejected and any("Số lời thoại" in m or "ngoặc kép" in m for m in rejected), reason


def test_polish_unglues_colon_and_quote_without_touching_urls_or_times() -> None:
    from yomiflow.translate.parse import polish

    assert polish("Part 1:The Start", "Phần 1:Khởi đầu") == "Phần 1: Khởi đầu"
    assert polish("hand.“Dark", "tay tôi.“Thiếu nữ") == "tay tôi. “Thiếu nữ"
    assert (
        polish("<t1>hand.</t1>“Dark", "<t1>tay tôi.</t1>“Thiếu nữ") == "<t1>tay tôi.</t1> “Thiếu nữ"
    )
    assert polish("10:30 https://a.b", "10:30 https://a.b") == "10:30 https://a.b"
    assert polish("Read Re:Kindle now", "Đọc Re:Kindle đi") == "Đọc Re:Kindle đi"
    assert polish("mailto:a@b.com", "mailto:a@b.com") == "mailto:a@b.com"
    assert polish("Steins:Gate", "Steins:Gate") == "Steins:Gate"


def test_refine_rejects_sentinel_truncation_and_dropped_glossary(tmp_path: Path) -> None:
    from yomiflow.bible.model import GlossaryEntry

    db, conn, vol, rin, notes = _flagged(tmp_path)
    bible = load_bible(conn, 1)
    bible.glossary.append(GlossaryEntry(source="morning", target="buổi sáng", status="confirmed"))
    save_bible(conn, 1, bible)
    good = "“Chào buổi sáng,” Rin nói rất nhẹ nhàng. “Cậu ngủ ngon không?”"
    repo.write_machine_translation(
        conn, segment_id=rin.id, text=good, origin="llm", model="m", cache_key=None, notes=notes
    )
    for bad in (
        "OK",
        "“Chào,” Rin nói. “Ổn?”",  # severe truncation vs draft
        "“Chào ngày mới,” Rin nói rất nhẹ nhàng. “Cậu ngủ ngon không?”",  # dropped glossary
    ):

        def _respond(_r: LLMRequest, text: str = bad) -> str:
            return f"[{rin.ordinal}] {text}"

        stats = _translator(db, MockProvider(responder=_respond)).refine_volume(
            vol, chapter_ids=[rin.chapter_id], force=True
        )
        assert stats.segments_written == 0 and stats.segments_failed == 1, bad
        assert repo.get_translations(conn, [rin.id])[rin.id].text == good


def test_glossary_patterns_are_whole_word_case_blind_and_built_once() -> None:
    # Built inline for every segment and term, a few thousand imported terms made QA take minutes.
    assert term_pattern("Holy Sword") is term_pattern("Holy Sword")
    assert term_pattern("Holy Sword").search("the holy sword shone")
    assert not term_pattern("Sword").search("a swordfish")


def test_qa_flags_glossary_drift_bible_suspect_and_friend_nouns(tmp_path: Path) -> None:
    from yomiflow.bible.model import Character, Edge, GlossaryEntry, assign_codes

    assert forbidden_pronouns("“Đây là bạn của anh, một bạn mới.”", "em", "anh") == []
    assert forbidden_pronouns("“Tình bạn này quý lắm.”", "tôi", "cậu") == []
    assert forbidden_pronouns("“Bạn mới đi đâu về?”", "tôi", "cậu") == ["bạn"]
    assert forbidden_pronouns("“Bạn tốt nhất đừng nói.”", "tôi", "cậu") == ["bạn"]

    _db, conn, vol = fixture_volume(tmp_path)
    segs = repo.list_segments(conn, volume_id=vol)
    bible = Bible(
        series="S",
        characters=[Character(id="rin", name="Rin"), Character(id="tomo", name="Tomo")],
        edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term="cậu", status="confirmed")],
        glossary=[GlossaryEntry(source="the", target="từ khóa chốt", status="confirmed")],
    )
    assign_codes(bible)
    save_bible(conn, 1, bible)
    # Give every speech segment a pronoun slip so rin→tomo accumulates >= 4 warnings,
    # and omit the confirmed glossary target on translated segments so glossary_drift fires.
    for s in segs:
        utts = repo.list_utterances(conn, [s.id])
        speech = [u for u in utts if u.kind == "speech"]
        if speech:
            text = " ".join("“Tao nói rồi.”" for _ in speech)
            notes = " ".join(
                f"⟦{s.ordinal}#{u.idx}|{bible.characters[0].code}>{bible.characters[1].code}⟧"
                for u in speech
            )
        else:
            text, notes = "Đoạn tường thuật bình thường.", ""
        repo.write_machine_translation(
            conn, segment_id=s.id, text=text, origin="llm", model="m", cache_key=None, notes=notes
        )
    issues = run_qa(conn, vol)
    assert any(i.segment_id is None and i.code == "glossary_drift" for i in issues)
    assert any(i.segment_id is None and i.code == "bible_suspect" for i in issues)
    # Dismissing a volume-level audit suppresses it on the next QA run while unchanged.
    vol_rows = [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]
    assert vol_rows
    for row in vol_rows:
        repo.resolve_qa_issue(conn, row.id)
    run_qa(conn, vol)
    assert not [r for r in repo.list_qa_issues(conn, volume_id=vol) if r.segment_id is None]


def test_refine_problem_allows_shrinking_a_bloated_draft() -> None:
    from yomiflow.translate.parse import refine_problem

    src = "He shook his head quietly and turned around to walk away."
    bloated = "Cậu ấy lắc đầu lặng lẽ rồi quay người bước đi. " * 4
    clean = "Cậu ấy lắc đầu lặng lẽ rồi quay người bước đi."
    assert refine_problem(bloated, clean, source_text=src) is None
    assert refine_problem(clean, "Lắc đầu.", source_text=src) is not None


def test_verify_chapter_facts_drops_hallucinated_quotes() -> None:
    from yomiflow.prescan.phase1 import ChapterFacts, Interaction, verify_chapter_facts

    text = (
        "[1] “I can’t believe you’re late again, Tomo-kun! Please hurry up right now!” Rin shouted."
    )
    facts = ChapterFacts(
        interactions=[
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="I can't believe you're late again, Tomo-kun!",
                address="Tomo-kun",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="...you're late again, Tomo-kun!",
                address="Tomo-kun-lead",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="I can't believe... hurry up right now!",
                address="Tomo-kun-mid",
            ),
            Interaction(
                speaker="Rin",
                addressee="Tomo",
                segment=1,
                quote="You are totally making this up out of thin air.",
                address="Senpai",
            ),
            Interaction(
                speaker="Tomo",
                addressee="Rin",
                segment=1,
                quote="Sorry!",  # short quote kept
                address="Rin",
            ),
        ]
    )
    verified = verify_chapter_facts(facts, text)
    assert [it.address for it in verified.interactions] == [
        "Tomo-kun",
        "Tomo-kun-lead",
        "Tomo-kun-mid",
        "Rin",
    ]
