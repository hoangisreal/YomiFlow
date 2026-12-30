"""bench/consistency.py: address and terms counted over the quarters of a volume."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.paths import REPO_ROOT

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, GlossaryEntry
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.usecases.library.importing import import_epub

pytestmark = pytest.mark.contract


def _module() -> Any:
    path = REPO_ROOT / "bench/consistency.py"
    spec = importlib.util.spec_from_file_location("consistency", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["consistency"] = mod
    spec.loader.exec_module(mod)
    return mod


def _volume(
    data: Path, address: list[str], hall: list[str], edge: str, term: str, marked: int = 0
) -> str:
    """Eight lines Rin says to Tomo about the guild hall, translated with these words for "you"
    and for the hall; the notebook has ``edge`` and ``term``. Line ``marked`` changes its words on
    purpose."""
    data.mkdir()
    line = "<p>“You left the guild hall early,” Rin said to Tomo.</p>"
    epub = build_epub(data / "b.epub", [Chapter("c1.xhtml", "One", line * 8)])
    with open_db(data / "yomiflow.db") as conn:
        vid = import_epub(conn, epub, books_dir=data / "books", series="S")
        bible = Bible(
            series="S",
            characters=[
                Character(id="rin", code="ri", name="Rin"),
                Character(id="tomo", name="Tomo"),
            ],
            edges=[Edge(src="rin", dst="tomo", self_term="tớ", other_term=edge)],
            glossary=[GlossaryEntry(source="guild hall", target=term)],
        )
        save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
        segs = repo.list_segments(conn, volume_id=vid)
        assert len(segs) == len(address) == len(hall)
        with transaction(conn):
            for i, seg in enumerate(segs):
                repo.write_machine_translation(
                    conn,
                    segment_id=seg.id,
                    text=f"“Tớ thấy {address[i]} rời {hall[i]} sớm,” Rin nói với Tomo.",
                    origin="llm",
                    model="m",
                    cache_key=None,
                    notes=f"⟦{i + 1}#1|ri>tomo{'|p=tớ/anh' if i + 1 == marked else ''}⟧",
                )
    return f"{data}:{vid}"


def test_lost_context_shows_in_the_quarter_where_it_was_lost(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    one = _volume(
        tmp_path / "one",
        ["cậu"] * 5 + ["anh", "anh", "cậu"],
        ["hội quán"] * 4 + ["sảnh"] * 2 + ["hội quán"] * 2,
        edge="cậu",
        term="hội quán",
        marked=6,
    )
    other = _volume(tmp_path / "other", ["anh"] * 8, ["hội quán"] * 8, "anh", "hội quán")
    assert _module().main([one, "--against", other]) == 0
    got = json.loads(capsys.readouterr().out)
    volume = got["volumes"][0]
    assert (volume["lines"], volume["translated"]) == (8, 8)
    assert volume["address"] == {"percent": 85.7, "lines": 7, "by_quarter": [100, 100, 100, 50]}
    assert volume["on_purpose"] == 1
    assert volume["terms"] == {"percent": 75.0, "lines": 8, "by_quarter": [100, 100, 0, 100]}
    assert got["against"]["address"]["percent"] == 100
    assert got["compared"] == [
        {
            "volumes": [1, 1],
            "shared_pairs": 1,
            "same_address": 0,
            "shared_terms": 1,
            "same_translation": 1,
        }
    ]
