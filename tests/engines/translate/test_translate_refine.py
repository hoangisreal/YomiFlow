"""Pronoun-fix, session self-review, editor refine, checkpoints and regression guards."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from support.pipeline import flagged_volume as _flagged
from support.pipeline import make_translator as _translator
from support.pipeline import run_mock_prescan as _prescan
from support.yf_helpers import fixture_volume, translator_responder

import yomiflow.engines.translate.run_base as run_base
import yomiflow.infra.store.db as db_module
from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import GlossaryEntry
from yomiflow.engines.lines import translator_note_of, with_translator_note
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.qa.volume_checks import unresolved_issues
from yomiflow.engines.translate.budget import estimate_source_tokens, pack_short_scenes_for_cache
from yomiflow.engines.translate.parse import ParsedLine
from yomiflow.engines.translate.state import Ctx, RefineMode, RunStats
from yomiflow.infra.llm.errors import (
    BudgetExceededError,
    FatalProviderError,
    MissingAPIKeyError,
    RequestRejectedError,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import LLMRequest, Message
from yomiflow.infra.store import repo
from yomiflow.shared.errors import Cancelled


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
def test_fix_replays_the_bytes_the_translation_sent_and_review_grows_one_talk(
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
    talks: dict[str, tuple[Message, ...]] = {}
    for req in reviewed:
        # One conversation per part: an agent that keeps it open is sent only the new scene.
        part = req.messages[1].content
        before = talks.get(part, req.messages[:3])
        assert req.messages[:-1] == before and part in {k[0] for k in translated}
        talks[part] = (*req.messages, Message(role="assistant", content="OK"))
        # The scene under review is shown as the book has it now, fix included.
        assert "À," in req.messages[-1].content
    assert session_cap == 1 or len(talks) < len(reviewed)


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


def test_pronoun_fix_keeps_notes_the_reply_left_out_and_lists_utterances(tmp_path: Path) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    fix = MockProvider(
        responder=lambda _r: f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"
    )
    _translator(db, fix).fix_pronouns(vol, {rin.id: ["dùng “mày”"]})
    assert f"{rin.ordinal}#1" in fix.calls[0].messages[-1].content  # utterance ids are asked for
    tr = repo.get_translations(conn, [rin.id])[rin.id]
    assert "Cậu" in tr.text and tr.notes == notes  # QA can still check the fixed line


@pytest.mark.parametrize("step", ["pronoun-fix", "redo", "editor", "session"])
@pytest.mark.parametrize("before", [None, "Ghi chú cũ."])
def test_a_note_written_while_the_model_answers_is_kept(
    tmp_path: Path, step: str, before: str | None
) -> None:
    """The line's notes were read before the call: saving the fix put the old ones back."""
    db, conn, vol, rin, notes = _flagged(tmp_path)

    def note(text: str | None) -> None:
        tr = repo.get_translations(conn, [rin.id])[rin.id]
        with db_module.transaction(conn):
            repo.set_translation_notes(
                conn, segment_id=rin.id, notes=with_translator_note(tr.notes, rin.ordinal, text)
            )

    note(before)

    def answer(req: LLMRequest) -> str:
        if "Mày ngủ ngon" not in "".join(m.content for m in req.messages):
            return "OK"
        note("Bánh mì kiểu Nhật.")
        return f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"

    eng = _translator(db, MockProvider(responder=answer))
    if step == "pronoun-fix":
        eng.fix_pronouns(vol, {rin.id: ["dùng “mày”"]})
    elif step == "redo":
        eng.fix_lines(vol, {rin.id: ["dịch lại"]}, mode="redo")
    else:
        eng.refine_volume(vol, mode="editor" if step == "editor" else "session")
    tr = repo.get_translations(conn, [rin.id])[rin.id]
    assert "Cậu ngủ" in tr.text
    assert translator_note_of(tr.notes) == "Bánh mì kiểu Nhật."
    assert tr.notes.startswith(notes)  # who speaks to whom is still there


def test_an_edit_the_user_was_faster_than_is_not_counted(tmp_path: Path) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)

    def answer(req: LLMRequest) -> str:
        if "Mày ngủ ngon" not in "".join(m.content for m in req.messages):
            return "OK"
        repo.set_human_translation(conn, segment_id=rin.id, text="“Chào.” Rin nói.")
        return f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"

    stats = _translator(db, MockProvider(responder=answer)).refine_volume(vol)
    assert repo.get_translations(conn, [rin.id])[rin.id].text == "“Chào.” Rin nói."
    assert (stats.edits_accepted, stats.segments_written) == (0, 0)


@pytest.mark.parametrize("mode", ["editor", "session"])
def test_a_stopped_refine_is_cancelled_not_done(tmp_path: Path, mode: RefineMode) -> None:
    db, _conn, vol, _rin, _notes = _flagged(tmp_path)
    stop = threading.Event()

    def answer(_req: LLMRequest) -> str:
        stop.set()
        return "OK"

    mock = MockProvider(responder=answer)
    with pytest.raises(Cancelled):
        _translator(db, mock, cancel=stop).refine_volume(vol, mode=mode)
    assert 0 < len(mock.calls) <= 2  # the scenes at work finish, no other starts


@pytest.mark.parametrize("standalone", [False, True])
def test_a_failed_fix_keeps_the_old_text_and_only_fatal_errors_stop_the_run(
    tmp_path: Path, standalone: bool
) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)

    def fix(answer: str | Exception) -> RunStats:
        def respond(_r: LLMRequest) -> str:
            if isinstance(answer, Exception):
                raise answer
            return answer

        mock = MockProvider(responder=respond)
        return _translator(db, mock).fix_pronouns(vol, {rin.id: ["x"]}, standalone=standalone)

    rejected = fix(f"[{rin.ordinal}]")
    assert rejected.segments_failed == 1 and rejected.segments_written == 0
    attempt = conn.execute(
        "SELECT error FROM translation_attempt WHERE segment_id = ? AND valid = 0", (rin.id,)
    ).fetchall()
    assert len(attempt) == 1 and attempt[0]["error"].startswith("soát xưng hô: ")
    refused = fix(RequestRejectedError("Content Exists Risk", 400))  # other scenes may go through
    assert refused.segments_written == 0
    for stops in (BudgetExceededError("cap"), FatalProviderError("401"), MissingAPIKeyError("k")):
        with pytest.raises(type(stops)):
            fix(stops)
    assert "Mày" in repo.get_translations(conn, [rin.id])[rin.id].text  # old text kept


def test_a_standalone_fix_may_be_as_short_as_the_line_it_replaces(tmp_path: Path) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    repo.write_machine_translation(
        conn, segment_id=rin.id, text="Mày?", origin="llm", model="m", cache_key=None, notes=notes
    )
    mock = MockProvider(responder=lambda _r: f"[{rin.ordinal}] Cậu?")
    _translator(db, mock).fix_pronouns(vol, {rin.id: ["x"]}, standalone=True)
    assert repo.get_translations(conn, [rin.id])[rin.id].text == "Cậu?"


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


def test_session_review_shows_the_draft_and_fixes_only_flagged_lines(
    tmp_path: Path,
) -> None:
    db, conn, vol, rin, _notes = _flagged(tmp_path)
    original = {sid: t.response for sid, t in repo.get_scene_turns(conn, [rin.scene_id]).items()}
    asked: list[LLMRequest] = []

    def reviewer(req: LLMRequest) -> str:
        asked.append(req)
        ask = req.messages[-1].content
        assert ask.startswith("Soát lại cảnh:")
        assert "## Bản dịch của cảnh cần soát\n[" in ask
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


@pytest.mark.parametrize("how", ["refused", "failed"])
def test_session_review_tells_what_a_scene_really_reads_like(tmp_path: Path, how: str) -> None:
    """A refused edit, or a scene whose question failed, is not in the conversation as it is."""
    db, _conn, vol, _rin, _notes = _flagged(tmp_path)
    earlier = "## Bản dịch các cảnh trước"
    parts: dict[str, list[str]] = {}

    def reviewer(req: LLMRequest) -> str:
        ask = req.messages[-1].content
        asked = parts.setdefault(req.messages[1].content, [])
        asked.append(ask)
        if len(asked) > 1:
            return "OK"
        if how == "failed":
            raise RequestRejectedError("no")
        first = ask.split("[", 1)[1].split("]", 1)[0]
        return f"[{first}] <t9>Bớt</t9>."  # a tag the original does not have

    stats = _translator(db, MockProvider(responder=reviewer)).refine_volume(vol, mode="session")
    assert stats.edits_accepted == 0
    talks = [asked for asked in parts.values() if len(asked) > 1]
    assert talks
    for first, second, *rest in talks:
        draft = first.split("cảnh cần soát\n", 1)[1].split("\n##", 1)[0]
        assert earlier in second and draft in second
        assert not any(earlier in later for later in rest)


@pytest.mark.parametrize("mode", ["editor", "session"])
def test_refine_checkpoint_follows_the_scene_draft_not_the_bible(
    tmp_path: Path, mode: RefineMode
) -> None:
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
    monkeypatch.setattr(run_base, "connect", tracking)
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


def test_refine_rejects_sentinel_truncation_and_dropped_glossary(tmp_path: Path) -> None:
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


def test_estimate_source_tokens_weights_japanese_and_strips_ruby() -> None:
    en_tok = estimate_source_tokens("Hello world", "en")
    ja_plain = estimate_source_tokens("こんにちは世界", "ja")
    ja_ruby = estimate_source_tokens("｜漢《かん》字", "ja")
    ja_no_ruby = estimate_source_tokens("漢字", "ja")
    assert en_tok == max(1, len("Hello world") // 4)
    assert ja_plain > en_tok
    assert ja_ruby == ja_no_ruby


def test_standalone_pronoun_fix_uses_compact_window_and_respects_locks(tmp_path: Path) -> None:
    db, conn, vol, rin, notes = _flagged(tmp_path)
    locked_seg = next(s for s in repo.list_segments(conn, scene_id=rin.scene_id) if s.id != rin.id)
    repo.set_human_translation(conn, segment_id=locked_seg.id, text="Bản sửa tay.")
    fix = MockProvider(
        responder=lambda _r: f"[{rin.ordinal}] “Chào,” Rin nói. “Cậu ngủ ngon không?”"
    )
    stats = _translator(db, fix).fix_pronouns(
        vol, {rin.id: ["dùng “mày”"], locked_seg.id: ["x"]}, standalone=True
    )
    assert stats.segments_written == 1
    assert len(fix.calls) == 1
    # Standalone sends dedicated pronoun_fix system prompt + user (no replayed assistant history).
    assert [m.role for m in fix.calls[0].messages] == ["system", "user"]
    assert fix.calls[0].messages[0].content.startswith("TASK: pronoun_fix")
    user_msg = fix.calls[0].messages[1].content
    assert f"[CẦN SỬA #{rin.ordinal}]" in user_msg
    assert f"[CẦN SỬA #{locked_seg.ordinal}]" not in user_msg
    assert f"{rin.ordinal}#1" in user_msg
    tr = repo.get_translations(conn, [rin.id, locked_seg.id])
    assert "Cậu" in tr[rin.id].text and tr[rin.id].notes == notes
    assert tr[locked_seg.id].text == "Bản sửa tay." and tr[locked_seg.id].human_locked


def test_refine_policy_skips_clean_scenes_in_editor_and_session_modes(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    _translator(db, mock).translate_volume(vol)
    # Remove any QA warnings so only scene complexity/dialogue decides gating.
    repo.replace_qa_issues(conn, volume_id=vol, issues=[])

    # Clear utterances on the last scene to simulate a narration-only clean scene.
    all_scenes = [
        sc for ch in repo.list_chapters(conn, vol) for sc in repo.list_scenes(conn, ch.id)
    ]
    assert len(all_scenes) >= 2
    last_segs = [s.id for s in repo.list_segments(conn, scene_id=all_scenes[-1].id)]
    conn.execute(
        f"DELETE FROM utterance WHERE segment_id IN ({','.join('?' * len(last_segs))})",
        last_segs,
    )
    conn.commit()
    editor_calls: list[LLMRequest] = []

    def responder(req: LLMRequest) -> str:
        editor_calls.append(req)
        return "OK"

    # policy="flagged" skips scenes with 0 QA warnings and <3 characters (and does not count
    # skipped scenes as scenes_reused).
    st_flagged = _translator(db, MockProvider(responder=responder)).refine_volume(
        vol, mode="editor", policy="flagged"
    )
    assert len(editor_calls) == 0
    assert st_flagged.scenes_reused == 0

    editor_calls.clear()
    st_sess = _translator(db, MockProvider(responder=responder)).refine_volume(
        vol, mode="session", policy="flagged"
    )
    assert len(editor_calls) == 0
    assert st_sess.scenes_reused == 0

    # policy="dialogue" keeps only scenes with dialogue utterances (skips the cleared last scene).
    editor_calls.clear()
    _translator(db, MockProvider(responder=responder)).refine_volume(
        vol, mode="editor", policy="dialogue"
    )
    assert 1 <= len(editor_calls) < len(all_scenes)

    # Add a third character to scene 0 via utterance notes -> policy="flagged" keeps it.
    bible = load_bible(conn, 1)
    from yomiflow.content.bible.model import Character

    bible.characters.append(Character(id="mika", code="mk", name="Mika", gender="female"))
    save_bible(conn, 1, bible)
    seg = repo.list_segments(conn, scene_id=all_scenes[0].id)[0]
    tr_seg = repo.get_translations(conn, [seg.id])[seg.id]
    repo.write_machine_translation(
        conn,
        segment_id=seg.id,
        text=tr_seg.text,
        origin="llm",
        model="m",
        cache_key=None,
        notes=f"⟦{seg.ordinal}#1|mk>rn⟧",
    )
    editor_calls.clear()
    _translator(db, MockProvider(responder=responder)).refine_volume(
        vol, mode="editor", policy="flagged", force=True
    )
    assert len(editor_calls) == 1

    # Add a QA warning to the last scene -> policy="flagged" must now review both scenes.
    last_seg = repo.list_segments(conn, scene_id=all_scenes[-1].id)[0]
    repo.replace_qa_issues(
        conn, volume_id=vol, issues=[(last_seg.id, "warning", "english", "leftover")]
    )
    editor_calls.clear()
    _translator(db, MockProvider(responder=responder)).refine_volume(
        vol, mode="editor", policy="flagged", force=True
    )
    assert len(editor_calls) == 2


def test_sequential_sub_batches_narrow_pronoun_pairs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    _prescan(db, vol, mock)
    bible = load_bible(conn, 1)
    # Add a third character who only appears in the first line of the scene.
    from yomiflow.content.bible.model import Anchor, Character, Edge

    bible.characters.append(Character(id="mika", code="mk", name="Mika", gender="female"))
    bible.edges.append(
        Edge(
            src="mika",
            dst="rin",
            self_term="em",
            other_term="chị",
            anchor=Anchor(volume=1, chapter=1, segment=1),
            status="confirmed",
        )
    )
    save_bible(conn, 1, bible)
    tr = _translator(db, mock)
    ch = repo.list_chapters(conn, vol)[0]
    sc = repo.list_scenes(conn, ch.id)[0]
    segs = repo.list_segments(conn, scene_id=sc.id)
    assert len(segs) >= 2
    ctx = tr._context(conn, vol, force=frozenset(), use_cache=False)
    tr._tls.scene_meta = {sc.id: (ch, "rin")}
    # First group has only segs[0] (without "Mika"); sub-batch pairs omit Mika.
    seen_reqs: list[str] = []

    def spy_call(
        _conn: sqlite3.Connection,
        _ctx: Ctx,
        _scene: repo.SceneRow,
        _need: list[repo.SegmentRow],
        request: str,
        _history: list[Message],
        _keys: dict[int, str],
        _utts: list[str],
        _depth: int = 0,
    ) -> dict[int, ParsedLine]:
        seen_reqs.append(request)
        return {}

    monkeypatch.setattr(tr, "_call_and_repair", spy_call)
    tr._sequential(conn, ctx, sc, [[segs[0]], [segs[1]]], [], {}, [], 0)
    assert len(seen_reqs) == 2
    assert "mk→rn" not in seen_reqs[0]
    assert "mk→rn" not in seen_reqs[1]


def test_compact_tags_prompt_and_gemini4_scene_packing(tmp_path: Path) -> None:
    from yomiflow.engines.translate import prompt

    _db, conn, _vol = fixture_volume(tmp_path)
    bible = load_bible(conn, 1)
    assert prompt.prompt_version(bible, compact_tags=False) == prompt.PLAIN_PROMPT_VERSION
    assert (
        prompt.prompt_version(bible, compact_tags=True)
        == f"{prompt.PLAIN_PROMPT_VERSION}{prompt.COMPACT_SUFFIX}"
    )
    # Japanese volume must resolve compact tag prompt version cleanly without KeyError.
    assert prompt.version_for(prompt.prompt_version(bible, compact_tags=True), "ja").endswith(
        "-ja-v1"
    )
    plain_sys = prompt.system_prompt(bible, "en", compact_tags=False)
    compact_sys = prompt.system_prompt(bible, "en", compact_tags=True)
    assert prompt.FORMAT_RULES in plain_sys
    assert prompt.COMPACT_FORMAT_RULES in compact_sys
    assert len(compact_sys) < len(plain_sys)

    scenes = [repo.SceneRow(id=i, chapter_id=1, ordinal=i, token_estimate=900) for i in range(1, 5)]
    assert len(pack_short_scenes_for_cache(scenes, model="deepseek-flash")) == 4
    packed = pack_short_scenes_for_cache(scenes, model="gemini-4-pro")
    # 900*3 = 2700 >= 2050, trailing 900 merges back into the last group.
    assert len(packed) == 1 and len(packed[0]) == 4
    packed_exact = pack_short_scenes_for_cache(
        [repo.SceneRow(id=i, chapter_id=1, ordinal=i, token_estimate=1100) for i in range(1, 5)],
        model="gemini-4-flash",
    )
    assert [len(g) for g in packed_exact] == [2, 2]
