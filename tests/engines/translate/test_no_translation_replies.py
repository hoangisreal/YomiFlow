"""A model that keeps answering without a single requested line stops the run (or moves the job
to the next model of its route) instead of failing every remaining line of the book; one that
only declines some scenes does not."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.probe import PROBE_SOURCE
from yomiflow.engines.translate.state import SILENT_SCENES, RouteEntry
from yomiflow.infra.llm.errors import AccountError, NoModelCallError, ProviderError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.shared.errors import code_of

NOTICE = "Sorry, I am unable to continue right now."
Responder = Callable[[LLMRequest], str]


def _runner(responder: Responder) -> LLMRunner:
    return LLMRunner(MockProvider(responder=responder), retry=RetryPolicy(sleep=lambda _: None))


def _translator(db: Path, responder: Responder, *chain: RouteEntry) -> Translator:
    return Translator(db, runner=_runner(responder), model="mock-model", concurrency=1, chain=chain)


def _is_probe(request: LLMRequest) -> bool:
    return any(PROBE_SOURCE in m.content for m in request.messages)


def _scene_of(request: LLMRequest) -> tuple[str, str]:
    """(chapter text, scene request) of a translate or repair call."""
    asked = [m.content for m in request.messages if m.content.startswith("Cảnh ")]
    return request.messages[1].content, asked[-1]


def test_a_model_that_never_translates_stops_the_run_and_says_what_it_answered(
    tmp_path: Path,
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    probes: list[bool] = []

    def silent(request: LLMRequest) -> str:
        probes.append(_is_probe(request))
        return NOTICE

    with pytest.raises(AccountError) as err:
        _translator(db, silent).translate_volume(vol)
    code, params = code_of(err.value) or ("", {})
    assert code == "llm_no_translation"
    assert params["reply"] == NOTICE and params["scenes"] == SILENT_SCENES
    segs = repo.list_segments(conn, volume_id=vol)
    assert len({s.scene_id for s in segs}) > SILENT_SCENES
    # One reminder of the format per scene, not every repair round, and one neutral test line.
    assert (probes.count(False), probes.count(True)) == (SILENT_SCENES * 2, 1)

    assert _translator(db, translator_responder).translate_volume(vol).segments_failed == 0
    assert len(repo.get_translations(conn, [s.id for s in segs])) == len(segs)


def test_an_agent_that_stops_asking_the_model_stops_the_run_too(tmp_path: Path) -> None:
    db, _conn, vol = fixture_volume(tmp_path)
    asked: list[int] = []

    def notice_only(_request: LLMRequest) -> str:
        asked.append(1)
        raise NoModelCallError("agent không gọi model", NOTICE)

    with pytest.raises(AccountError) as err:
        _translator(db, notice_only).translate_volume(vol)
    assert (code_of(err.value) or ("", {}))[0] == "llm_no_translation"
    # Each scene and the test line are tried twice, without the waits for a busy server.
    assert len(asked) == (SILENT_SCENES + 1) * 2


def test_a_model_that_only_declines_some_scenes_does_not_block_the_book(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    declined: set[tuple[str, str]] = set()

    def picky(request: LLMRequest) -> str:
        if _is_probe(request):
            return translator_responder(request)
        if request.messages[-1].content.startswith("# Vài đoạn"):
            return NOTICE  # it declines the same lines asked on their own
        scene = _scene_of(request)
        if len(declined) < SILENT_SCENES or scene in declined:
            declined.add(scene)
            return NOTICE
        return translator_responder(request)

    stats = _translator(db, picky).translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    done = repo.get_translations(conn, [s.id for s in segs])
    left = [s for s in segs if s.id not in done]
    assert len({s.scene_id for s in left}) == SILENT_SCENES and done
    assert stats.segments_failed == len(left)
    # A resume with the same model meets the same scenes first and still ends normally.
    assert _translator(db, picky).translate_volume(vol).segments_failed == len(left)


def test_a_scene_answered_with_nothing_does_not_break_the_next_part(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    empty: set[tuple[str, str]] = set()

    def one_empty(request: LLMRequest) -> str:
        if _is_probe(request):
            return translator_responder(request)
        if request.messages[-1].content.startswith("# Vài đoạn"):
            return ""
        scene = _scene_of(request)
        if not empty or scene in empty:
            empty.add(scene)
            return ""
        return translator_responder(request)

    # One scene per session: the next part opens with the end of the scene that has no answer.
    translator = Translator(
        db, runner=_runner(one_empty), model="mock-model", concurrency=1, session_cap=1
    )
    stats = translator.translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    done = repo.get_translations(conn, [s.id for s in segs])
    left = [s for s in segs if s.id not in done]
    assert len({s.scene_id for s in left}) == 1
    assert stats.segments_failed == len(left)


def _error_on_probe(request: LLMRequest) -> str:
    if _is_probe(request):
        raise ProviderError("agent: internal error")
    return NOTICE


@pytest.mark.parametrize("first", [lambda _r: NOTICE, _error_on_probe])
def test_every_line_is_translated_by_the_next_model_of_the_route(
    tmp_path: Path, first: Responder
) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    stats = _translator(
        db, first, RouteEntry(_runner(translator_responder), "second-model")
    ).translate_volume(vol)
    segs = repo.list_segments(conn, volume_id=vol)
    done = repo.get_translations(conn, [s.id for s in segs])
    assert len(done) == len(segs) and {t.model for t in done.values()} == {"second-model"}
    assert (stats.segments_failed, stats.model_switches) == (0, 1)


def test_a_scene_still_on_the_old_model_does_not_count_against_the_new_one(
    tmp_path: Path,
) -> None:
    db, _conn, _vol = fixture_volume(tmp_path)
    engine = _translator(
        db, lambda _r: NOTICE, RouteEntry(_runner(translator_responder), "second-model")
    )
    route = engine._route
    assert engine._switch_after(0, route, AccountError("hết quota"))
    with pytest.raises(AccountError):  # sent back to be translated by the model now in use
        engine._check_silent(1, NOTICE, route[0].runner, 0, route)
    assert engine._silent_scenes == set()
