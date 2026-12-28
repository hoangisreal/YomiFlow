"""Lines a run could not translate: tags put right without a model, a second pass after an
outage, then one small request per scene to each model that is left (translate/rescue.py)."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from support.pipeline import make_runner
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.segment.placeholder import mend
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RouteEntry
from yomiflow.infra.llm.errors import (
    AccountError,
    BudgetExceededError,
    FatalProviderError,
    RefusalError,
    TransientError,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.shared.errors import Cancelled

Responder = Callable[[LLMRequest], str]


@pytest.mark.parametrize(
    ("source", "answer", "mended"),
    [
        ("No tags here.", "<t1>Không có thẻ.</t1>", "Không có thẻ."),
        ("<t1>All of it.</t1>", "Tất cả.", "<t1>Tất cả.</t1>"),
        ("<t1/> After an image.", "Sau ảnh.", "<t1/> Sau ảnh."),
        ("<t1><t2>Both.</t2></t1>", "<t2>Cả hai.", "<t1><t2>Cả hai.</t2></t1>"),
        ("A <t1>big</t1> dog.", "Một con chó <t2>to</t2>.", "Một con chó <t1>to</t1>."),
        ("A <t1>big</t1> dog.", "Con <t3/> chó <t1>to</t1>.", "Con chó <t1>to</t1>."),
        # Only a translator can say which words were emphasised.
        ("A <t1>big</t1> dog.", "Một con chó to.", None),
        ("<t1>A</t1> big <t2>dog</t2>.", "<t3>Một</t3> con chó to.", None),
        # Numbers off by one: which words were bold and which in italics is a guess.
        ("<t1>Sun</t1> and <t2>moon</t2>.", "<t2>Trời</t2> và <t3>trăng</t3>.", None),
        # A tag between two words was their only gap; one inside a word was not.
        ("One two.", "Một<t1/>hai.", "Một hai."),
        ("One two.", "Mộ<t1>t</t1> hai.", "Một hai."),
        ("One. Two.", "Một.<t1/>Hai<t2/>.", "Một. Hai."),
        ("One two.", "“<t1/>Một<t1/><t2/>hai.<t3/>”", "“Một hai.”"),
        ("A <t1>big</t1> dog.", "Một<t2/>con chó <t1>to</t1>.", "Một con chó <t1>to</t1>."),
    ],
)
def test_tags_are_mended_only_when_the_source_leaves_no_choice(
    source: str, answer: str, mended: str | None
) -> None:
    assert mend(source, answer) == mended


def _is_rescue(request: LLMRequest) -> bool:
    return request.messages[-1].content.startswith("# Vài đoạn còn thiếu")


def _asked(request: LLMRequest) -> list[int]:
    line = re.search(r"^Dịch các đoạn: (.*)$", request.messages[-1].content, re.M)
    assert line is not None
    return [int(n) for n in re.findall(r"\[(\d+)\]", line[1])]


def _rescued(request: LLMRequest) -> str:
    source = dict(re.findall(r"^EN (\d+): (.*)$", request.messages[-1].content, re.M))
    return "\n".join(f"[{n}] CỨU·{source[str(n)]}" for n in _asked(request))


def _skips(ordinal: int, then: Responder) -> Responder:
    """Translates every line but one, however often it is asked; ``then`` answers the rescue."""

    def answer(request: LLMRequest) -> str:
        if _is_rescue(request):
            return then(request)
        reply = translator_responder(request)
        return "\n".join(x for x in reply.splitlines() if not x.startswith(f"[{ordinal}] "))

    return answer


def _line(conn: sqlite3.Connection, vol: int, ordinal: int) -> repo.TranslationRow | None:
    chapter = repo.list_chapters(conn, vol)[0]
    seg = next(s for s in repo.list_segments(conn, chapter_id=chapter.id) if s.ordinal == ordinal)
    return repo.get_translations(conn, [seg.id]).get(seg.id)


def test_a_line_that_keeps_failing_is_asked_alone_with_its_neighbours(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    first = repo.list_chapters(conn, vol)[0]
    mock = MockProvider(responder=_skips(2, _rescued))
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(
        vol, chapter_ids=[first.id]
    )
    assert (stats.segments_failed, stats.segments_rescued) == (0, 1)
    line = _line(conn, vol, 2)
    assert line is not None and line.text.startswith("CỨU·")
    assert (line.origin, line.flag, line.cache_key) == ("llm", None, "")
    [ask] = [c for c in mock.calls if _is_rescue(c)]
    assert _asked(ask) == [2] and len(ask.messages) == 2  # not the whole chapter session
    assert "\n[1] VI·" in ask.messages[-1].content  # what comes before it, translated
    assert repo.get_volume(conn, vol).status == "translating"  # chapter two was not asked for


def test_the_next_models_are_asked_when_the_first_fails_too(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    first = repo.list_chapters(conn, vol)[0]

    def refuses(_request: LLMRequest) -> str:
        raise RefusalError("no")

    def broke(_request: LLMRequest) -> str:
        raise AccountError("no credit", 402)

    main = MockProvider(responder=_skips(2, refuses))
    second, reviewer = MockProvider(responder=broke), MockProvider(responder=_rescued)
    stats = Translator(
        db,
        runner=make_runner(main),
        model="m",
        chain=[RouteEntry(make_runner(second), "second")],
        rescuers=[RouteEntry(make_runner(reviewer), "reviewer")],
    ).translate_volume(vol, chapter_ids=[first.id])
    assert (stats.segments_failed, stats.model_switches) == (0, 0)
    assert (len(second.calls), len(reviewer.calls)) == (1, 1)
    line = _line(conn, vol, 2)
    assert line is not None and (line.model, line.flag) == ("reviewer", "fallback")


def test_a_line_no_model_gets_right_is_counted_once_with_its_reason(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    first = repo.list_chapters(conn, vol)[0]
    mock = MockProvider(responder=_skips(2, lambda _r: "Không dịch được."))
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(
        vol, chapter_ids=[first.id]
    )
    assert (stats.segments_failed, stats.segments_rescued) == (1, 0)
    assert _line(conn, vol, 2) is None
    row = conn.execute(
        "SELECT error FROM translation_attempt WHERE valid = 0 ORDER BY id DESC"
    ).fetchone()
    assert row["error"] == "[2] thiếu đoạn này"


def test_a_model_that_fails_the_whole_book_is_not_asked_line_by_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yomiflow.engines.translate.rescue.RESCUE_MAX_LINES", 0)
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=_skips(2, _rescued))
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)
    assert stats.segments_failed and not any(_is_rescue(c) for c in mock.calls)


def test_a_scene_lost_to_an_outage_is_translated_again_in_its_chapter(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    first = repo.list_chapters(conn, vol)[0]
    lost: list[str] = []

    def flaky(request: LLMRequest) -> str:
        ask = request.messages[-1].content
        if ask.startswith("Cảnh 1.") and not lost:
            lost.append(ask)
            raise TransientError("HTTP 503")
        return translator_responder(request)

    mock = MockProvider(responder=flaky)
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(
        vol, chapter_ids=[first.id]
    )
    assert lost and (stats.segments_failed, stats.segments_rescued) == (0, 0)
    # A scene without an answer is no turn: vendors refuse an empty message.
    assert all(m.content.strip() for c in mock.calls for m in c.messages)


def _with_a_missing_line(tmp_path: Path) -> tuple[Path, sqlite3.Connection, int, list[int]]:
    """A volume translated but for line 2 of chapter one, and the ids of that line's scene."""
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=_skips(2, lambda _r: "Không dịch được."))
    Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)
    first = repo.list_chapters(conn, vol)[0]
    segs = repo.list_segments(conn, chapter_id=first.id)
    scene = next(s.scene_id for s in segs if s.ordinal == 2)
    return db, conn, vol, [s.id for s in segs if s.scene_id == scene]


def test_the_lines_beside_a_missing_one_are_still_fixed_and_edited(tmp_path: Path) -> None:
    db, conn, vol, ids = _with_a_missing_line(tmp_path)
    beside = ids[0]
    mock = MockProvider(responder=lambda _r: "[1] SỬA·Câu này đã được sửa lại cho đúng.")
    Translator(db, runner=make_runner(mock), model="m").fix_pronouns(vol, {beside: ["sai"]})
    assert len(mock.calls) == 1
    assert repo.get_translations(conn, [beside])[beside].text.startswith("SỬA·")
    mock = MockProvider(responder=lambda _r: "OK")
    Translator(db, runner=make_runner(mock), model="m").refine_volume(vol, mode="session")
    scenes = [sc for c in repo.list_chapters(conn, vol) for sc in repo.list_scenes(conn, c.id)]
    assert len(mock.calls) == len(scenes)
    assert repo.get_translations(conn, ids).keys() == {i for i in ids if i != ids[1]}


def test_a_redo_counts_the_asked_line_that_has_no_translation(tmp_path: Path) -> None:
    db, _conn, vol, ids = _with_a_missing_line(tmp_path)
    mock = MockProvider(responder=lambda _r: "[1] LẠI·Câu này đã được dịch lại từ đầu.")
    stats = Translator(db, runner=make_runner(mock), model="m").fix_lines(
        vol, {ids[0]: ["sai"], ids[1]: ["thiếu"]}, mode="redo"
    )
    assert (stats.segments_written, stats.segments_failed) == (1, 1)


@pytest.mark.parametrize("spare", ["fallback", "reviewer"])
def test_a_spare_model_that_no_longer_exists_does_not_stop_the_book(
    tmp_path: Path, spare: str
) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def gone(_request: LLMRequest) -> str:
        raise FatalProviderError("no such model", 404)

    main = MockProvider(responder=_skips(2, lambda _r: "Không dịch được."))
    entry = [RouteEntry(make_runner(MockProvider(responder=gone)), "gone")]
    stats = Translator(
        db,
        runner=make_runner(main),
        model="m",
        chain=entry if spare == "fallback" else [],
        rescuers=entry if spare == "reviewer" else [],
    ).translate_volume(vol)
    assert stats.segments_failed == len(repo.last_failures(conn, vol)) > 0


def test_the_budget_and_stop_end_a_rescue(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def spent(_request: LLMRequest) -> str:
        raise BudgetExceededError("spent")

    mock = MockProvider(responder=_skips(2, spent))
    with pytest.raises(BudgetExceededError):
        Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)

    def stops(_request: LLMRequest) -> str:
        eng.cancel.set()
        return "Không dịch được."

    mock = MockProvider(responder=_skips(2, stops))
    spare = RouteEntry(make_runner(MockProvider(responder=_rescued)), "spare")
    eng = Translator(db, runner=make_runner(mock), model="m", rescuers=[spare])
    with pytest.raises(Cancelled):
        eng.translate_volume(vol)


def test_a_failed_line_typed_by_hand_during_the_run_is_not_a_failure(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    first = repo.list_chapters(conn, vol)[0]
    line = next(s for s in repo.list_segments(conn, chapter_id=first.id) if s.ordinal == 2)

    def typed(request: LLMRequest) -> str:
        if repo.last_failures(conn, vol).get(line.id):
            repo.set_human_translation(conn, segment_id=line.id, text="Gõ tay.")
        return _skips(2, lambda _r: "Không dịch được.")(request)

    mock = MockProvider(responder=typed)
    stats = Translator(db, runner=make_runner(mock), model="m", concurrency=1).translate_volume(vol)
    assert repo.get_translations(conn, [line.id])[line.id].text == "Gõ tay."
    assert stats.segments_failed == len(repo.last_failures(conn, vol))


def test_a_rescue_asks_the_models_the_user_just_chose(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    last = repo.list_chapters(conn, vol)[-1]
    count = len(repo.list_scenes(conn, last.id))
    chosen = MockProvider(responder=_rescued)
    seen: list[LLMRequest] = []

    def answer(request: LLMRequest) -> str:
        seen.append(request)
        if len(seen) >= count:  # the last scene runs: nothing after it would apply the switch
            eng.switch_route([RouteEntry(make_runner(chosen), "chosen")])
        return _skips(2, lambda _r: "Không dịch được.")(request)

    mock = MockProvider(responder=answer)
    eng = Translator(db, runner=make_runner(mock), model="m", concurrency=1)
    stats = eng.translate_volume(vol, chapter_ids=[last.id])
    assert stats.segments_failed == 0 and len(chosen.calls) == 1
    assert not any(_is_rescue(c) for c in mock.calls)


def test_a_rescue_waits_for_the_cheap_hours_of_the_model_it_asks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    waited: list[str] = []
    monkeypatch.setattr(
        "yomiflow.engines.translate.run_base.has_offpeak", lambda model, _vendor: model == "cheap"
    )
    monkeypatch.setattr(
        "yomiflow.engines.translate.run_base.seconds_until_offpeak",
        lambda _now: 0.0 if waited else 30.0,
    )
    main = MockProvider(responder=_skips(2, lambda _r: "Không dịch được."))
    cheap = MockProvider(responder=_rescued)
    eng = Translator(
        db,
        runner=make_runner(main),
        model="m",
        chain=[RouteEntry(make_runner(cheap), "cheap")],
        offpeak_only=True,
    )

    def nap(_seconds: float) -> bool:
        waited.append("nap")
        return False  # not woken by Stop

    monkeypatch.setattr(eng, "_sleep", nap)
    assert eng.translate_volume(vol).segments_failed == 0
    assert waited == ["nap"] and cheap.calls
