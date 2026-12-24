"""A scene translated without its speaker notes is asked for the notes alone, once: without them
no address check can look at it."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from support.pipeline import make_runner
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.lines import parse_notes
from yomiflow.engines.translate.engine import Translator
from yomiflow.infra.llm.errors import (
    AccountError,
    LLMError,
    SandboxViolationError,
    TransientError,
)
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo

ASK = "Bản dịch trên thiếu ghi chú người nói"


def _asks(mock: MockProvider) -> list[LLMRequest]:
    return [c for c in mock.calls if c.messages[-1].content.startswith(ASK)]


@pytest.fixture(autouse=True)
def _small_scenes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("yomiflow.engines.translate.scene.NOTES_MIN_MISSING", 1)


def test_missing_notes_are_asked_alone_and_stored(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def answer(request: LLMRequest) -> str:
        last = request.messages[-1].content
        if not last.startswith(ASK):
            return translator_responder(request)
        ids = re.findall(r"\d+#\d+", last.splitlines()[0])
        # A note nobody asked for is not taken.
        return "\n".join(f"⟦{i}|RI>TO⟧" for i in ids) + "\n⟦999#1|RI>TO⟧"

    mock = MockProvider(responder=answer)
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)
    assert stats.segments_failed == 0
    asks = _asks(mock)
    assert asks and all(c.messages[-2].role == "assistant" for c in asks)  # in the same session
    segs = repo.list_segments(conn, volume_id=vol)
    lines = repo.get_translations(conn, [s.id for s in segs])
    speech = {
        (u.segment_id, u.idx)
        for u in repo.list_utterances(conn, [s.id for s in segs])
        if u.kind == "speech"
    }
    noted = {(sid, n.utterance) for sid, line in lines.items() for n in parse_notes(line.notes)}
    assert speech and noted == speech


def test_the_translation_is_kept_when_the_notes_cannot_be_had(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def answer(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith(ASK):
            raise TransientError("503")
        return translator_responder(request)

    mock = MockProvider(responder=answer)
    stats = Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)
    ids = [s.id for s in repo.list_segments(conn, volume_id=vol)]
    assert _asks(mock) and stats.segments_failed == 0
    assert len(repo.get_translations(conn, ids)) == len(ids)


def test_the_compact_format_may_leave_notes_out(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    Translator(db, runner=make_runner(mock), model="m", compact_tags=True).translate_volume(vol)
    assert _asks(mock) == []


def test_a_few_missing_notes_are_not_worth_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("yomiflow.engines.translate.scene.NOTES_MIN_MISSING", 1000)
    db, _conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=translator_responder)
    Translator(db, runner=make_runner(mock), model="m").translate_volume(vol)
    assert _asks(mock) == []


@pytest.mark.parametrize("error", [SandboxViolationError("left its folder"), AccountError("402")])
def test_what_stops_a_run_is_not_lost_with_the_notes(tmp_path: Path, error: LLMError) -> None:
    db, conn, vol = fixture_volume(tmp_path)

    def answer(request: LLMRequest) -> str:
        if request.messages[-1].content.startswith(ASK):
            raise error
        return translator_responder(request)

    mock = MockProvider(responder=answer)
    run = Translator(db, runner=make_runner(mock), model="m", concurrency=1)
    if isinstance(error, SandboxViolationError):
        with pytest.raises(SandboxViolationError):  # an agent says so once
            run.translate_volume(vol)
        assert len(_asks(mock)) == 1
    else:  # an empty account says so again when the next scene asks
        assert run.translate_volume(vol).segments_failed == 0
    segs = repo.list_segments(conn, volume_id=vol)
    assert repo.get_translations(conn, [s.id for s in segs])  # the lines of the scene are kept


def test_a_model_that_failed_its_repair_is_not_asked_for_notes(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)

    def answer(request: LLMRequest) -> str:
        if len(request.messages) > 2:
            raise TransientError("busy")
        return "".join(translator_responder(request).splitlines()[:1])

    mock = MockProvider(responder=answer)
    Translator(db, runner=make_runner(mock), model="m", concurrency=1).translate_volume(vol)
    assert _asks(mock) == []
