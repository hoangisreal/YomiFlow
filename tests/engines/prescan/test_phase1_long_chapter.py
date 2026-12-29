"""Phase 1 maps every part of a chapter longer than MAP_MAX_CHARS (audit: silent truncation)."""

import json
import threading
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub
from support.yf_helpers import translator_responder

from yomiflow.engines.prescan import phase1
from yomiflow.engines.prescan.chapter_map import split_for_map
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.prescan.prompts import MAP_MAX_CHARS
from yomiflow.infra.llm.errors import AccountError
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.shared.errors import Cancelled
from yomiflow.usecases.library.importing import import_epub

LATE_NAME = "Zephyrine"


def _long_volume(tmp_path: Path) -> tuple[Path, int]:
    filler = "The wind moved slowly across the empty fields while the town kept sleeping. " * 3
    paras = [f"<p>{filler}({n})</p>" for n in range(800)]  # ~185k chars of plain text
    paras.append(f"<p>“Wait,” {LATE_NAME} said to Rin.</p>")
    epub = build_epub(tmp_path / "long.epub", [Chapter("c.xhtml", "Long", "".join(paras))])
    db = tmp_path / "state.db"
    conn = connect(db)
    vol = import_epub(conn, epub, books_dir=tmp_path / "books", series="S")
    conn.close()
    return db, vol


def test_a_name_after_the_map_limit_reaches_a_map_call(tmp_path: Path) -> None:
    db, vol = _long_volume(tmp_path)
    maps: list[str] = []

    def responder(request: LLMRequest) -> str:
        if request.messages[0].content.startswith("TASK: map"):
            maps.append(request.messages[-1].content)
            present = ["Rin", LATE_NAME] if LATE_NAME in maps[-1] else ["Rin"]
            return json.dumps({"present": present, "interactions": []})
        return translator_responder(request)

    runner = LLMRunner(MockProvider(responder=responder))
    run_prescan(db, vol, map_runner=runner, map_model="m", reduce_runner=runner, reduce_model="r")

    assert len(maps) >= 2  # the chapter was split, not cut
    assert any(LATE_NAME in body for body in maps)
    assert all("[…]" not in body for body in maps)
    assert all(len(body) < MAP_MAX_CHARS + 2_000 for body in maps)  # + cast and heading

    # The merged facts are checkpointed once per chapter: a rerun pays for no map call.
    maps.clear()
    run_prescan(db, vol, map_runner=runner, map_model="m", reduce_runner=runner, reduce_model="r")
    assert maps == []
    conn = connect(db)
    done = repo.latest_event(conn, volume_id=vol, kind="prescan.done")
    conn.close()
    assert done is not None and done["map_failed"] == []


@pytest.mark.parametrize("recut", [False, True])
def test_a_part_paid_for_is_not_asked_again_when_a_later_one_ends_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recut: bool
) -> None:
    db, vol = _long_volume(tmp_path)
    maps: list[str] = []
    broke = True

    def responder(request: LLMRequest) -> str:
        if not request.messages[0].content.startswith("TASK: map"):
            return translator_responder(request)
        if broke and maps:
            raise AccountError("no credit left")
        maps.append(request.messages[-1].content)
        present = ["Rin", LATE_NAME] if LATE_NAME in maps[-1] else ["Rin"]
        return json.dumps({"present": present, "interactions": []})

    runner = LLMRunner(MockProvider(responder=responder))
    models = {"map_runner": runner, "map_model": "m", "reduce_runner": runner, "reduce_model": "r"}
    with pytest.raises(AccountError):
        run_prescan(db, vol, **models)  # type: ignore[arg-type]
    broke = False
    if recut:  # a reimport moved a scene break: as many parts, cut elsewhere
        maps.clear()
        halves = range(1, 101), range(101, 802)
        cut = ["\n".join(f"[{n}] {n}" for n in half) for half in halves]
        monkeypatch.setattr(phase1, "split_for_map", lambda *_a: cut)
    run_prescan(db, vol, **models)  # type: ignore[arg-type]
    assert len(maps) == 2
    assert len(set(maps)) == 2  # every part once, the first one from the first run


def test_stop_does_not_wait_for_the_other_parts_of_a_long_chapter(tmp_path: Path) -> None:
    db, vol = _long_volume(tmp_path)
    maps: list[str] = []
    cancel = threading.Event()

    def responder(request: LLMRequest) -> str:
        if not request.messages[0].content.startswith("TASK: map"):
            return translator_responder(request)
        maps.append(request.messages[-1].content)
        cancel.set()
        return json.dumps({"present": ["Rin"], "interactions": []})

    def run(stop: threading.Event) -> None:
        one = LLMRunner(MockProvider(responder=responder), cancel=stop)
        models = {"map_runner": one, "map_model": "m", "reduce_runner": one, "reduce_model": "r"}
        run_prescan(db, vol, cancel=stop, **models)  # type: ignore[arg-type]

    with pytest.raises(Cancelled):
        run(cancel)
    assert len(maps) == 1
    run(threading.Event())
    assert len(maps) == len(set(maps)) == 2  # the first part was kept


@pytest.mark.parametrize(
    ("scenes", "limit", "parts"),
    [
        pytest.param([["x"], ["y", "z"]], MAP_MAX_CHARS, ["x\ny\nz"], id="short chapter whole"),
        pytest.param(  # the first "c" paragraph would still fit: its scene stays together
            [["a" * 40] * 2, ["b" * 40] * 2, ["c" * 40] * 2],
            205,
            ["\n".join(["a" * 40] * 2 + ["b" * 40] * 2), "\n".join(["c" * 40] * 2)],
            id="cut between scenes",
        ),
        pytest.param(
            [["1" * 30, "2" * 30, "3" * 30]],
            70,
            ["1" * 30 + "\n" + "2" * 30, "3" * 30],
            id="long scene cut between paragraphs",
        ),
    ],
)
def test_split_for_map(scenes: list[list[str]], limit: int, parts: list[str]) -> None:
    got = split_for_map(scenes, limit=limit)
    assert got == parts
    assert "\n".join(got) == "\n".join(p for s in scenes for p in s)  # nothing dropped
