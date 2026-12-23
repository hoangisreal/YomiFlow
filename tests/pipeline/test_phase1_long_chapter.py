"""Phase 1 maps every part of a chapter longer than MAP_MAX_CHARS (audit: silent truncation)."""

import json
from pathlib import Path

from support.epub_builder import Chapter, build_epub
from support.yf_helpers import translator_responder

from yomiflow.engines.prescan.chapter_map import split_for_map
from yomiflow.engines.prescan.phase1 import run_prescan
from yomiflow.engines.prescan.prompts import MAP_MAX_CHARS
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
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


def test_split_for_map_prefers_scene_boundaries() -> None:
    a, b, c = ["a" * 40] * 2, ["b" * 40] * 2, ["c" * 40] * 2
    assert split_for_map([a, b, c], limit=170) == ["\n".join(a + b), "\n".join(c)]


def test_split_for_map_cuts_an_over_long_scene_between_paragraphs() -> None:
    scene = [f"{n}" * 30 for n in range(5)]
    parts = split_for_map([scene], limit=70)
    assert parts == ["\n".join(scene[:2]), "\n".join(scene[2:4]), scene[4]]
    assert "\n".join(parts) == "\n".join(scene)  # nothing dropped


def test_split_for_map_keeps_a_short_chapter_whole() -> None:
    scenes = [["x"], ["y", "z"]]
    assert split_for_map(scenes, limit=MAP_MAX_CHARS) == ["x\ny\nz"]
