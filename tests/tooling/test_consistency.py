"""bench/consistency.py: address and terms counted over the quarters of a volume."""

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub
from support.paths import REPO_ROOT, load_script

from yomiflow.content.bible.io import freeze, save_bible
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


def test_mark_does_not_excuse_a_third_term(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    book = _volume(
        tmp_path / "one", ["mày"] + ["cậu"] * 7, ["hội quán"] * 8, "cậu", "hội quán", marked=1
    )
    assert _module().main([book]) == 0
    result = json.loads(capsys.readouterr().out)["volumes"][0]
    assert result["on_purpose"] == 0
    assert result["address"]["percent"] == 87.5
    assert result["evidence"] == {
        "speech": 8,
        "unscored": 0,
        "flagged": 1,
        "both": 7,
        "one": 0,
        "neither": 0,
    }


def test_repeated_and_ambiguous_notes_do_not_inflate_coverage(tmp_path: Path) -> None:
    data = tmp_path / "book"
    _volume(data, ["cậu"] * 8, ["hội quán"] * 8, "cậu", "hội quán")
    mod = _module()
    with open_db(data / "yomiflow.db") as conn, transaction(conn):
        conn.execute("UPDATE translation SET notes=notes||notes")
        conn.execute("UPDATE translation SET notes=notes||'⟦1#1|tomo>ri⟧' WHERE segment_id=1")
        result = mod.figures(mod.measure(conn, 1))
    assert result["address"]["lines"] == 7 and result["evidence"]["unscored"] == 1


def test_blind_sample_includes_every_alert_but_no_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _volume(tmp_path / "sample", ["cậu"] * 4 + ["anh"] * 4, ["hội"] * 8, "cậu", "hội", 5)
    mod = _module()
    args = [data, "--sample", "1"]
    assert mod.main(args) == 0
    sample = json.loads(capsys.readouterr().out)["volumes"][0]["sample"]
    # Three violations (6-8), one deliberate exception (5), one unflagged from 1-4.
    assert len(sample) == 5 and all(len(row) == 2 and row[1] == 1 for row in sample)
    assert {5, 6, 7, 8} < {row[0] for row in sample} <= set(range(1, 9))
    assert mod.main(args) == 0
    assert json.loads(capsys.readouterr().out)["volumes"][0]["sample"] == sample


def test_context_baseline_uses_each_frozen_notebook_and_no_old_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "bench"))
    bench = load_script("bench/context_bench.py")
    with open_db(tmp_path / "yomiflow.db") as db:
        for v in range(1, 6):
            chapters = [
                Chapter(
                    f"{i}.xhtml",
                    str(i),
                    (
                        f"<p>Volume {v} chapter {i}. "
                        + "A visitor brought a paper lantern. " * 3
                        + "</p>"
                    )
                    * 8,
                )
                for i in range(6)
            ]
            book = build_epub(tmp_path / f"{v}.epub", chapters)
            vid = import_epub(db, book, books_dir=tmp_path / "books", series="Ink", volume=v)
            bible = Bible(series="Ink", style_notes=f"Voice {v}")
            snapshot = freeze(db, repo.get_volume(db, vid).series_id, bible)
            for chapter in repo.list_chapters(db, vid):
                for scene in repo.list_scenes(db, chapter.id):
                    repo.put_scene_turn(
                        db,
                        scene_id=scene.id,
                        request="unused",
                        response="NEVER_REPLAY",
                        snapshot_hash=snapshot,
                        model="different",
                    )
        books = bench.corpus(db)
        assert [b.style_notes for b, _ in books] == [f"Voice {v}" for v in range(1, 6)]
        for bible, items in books:
            chosen = bench.sample(items)
            assert [s.quarter for s in chosen] == [1, 1, 2, 3, 3, 4]
            ctx = bench.baseline(bible, bench.split_noun_bank(bible), chosen[0])
            req = bench.request(db, bible, chosen[0], ctx)
            assert req.model == "gemini-helium-low"
            assert "NEVER_REPLAY" not in req.model_dump_json()
        pair = bench.Pair(chosen[0], "A", {"A": req, "C": req}, "reference")
        bench.bind_plan(tmp_path, [pair])
        number = pair.item.scene.id
        # Eight lines of 4 + 3 * 6 words. C alone gets a major error, in both positions.
        for arm in ("A", "C"):
            (tmp_path / f"{bench.VERSION}-{number}-{arm}.json").write_text(
                json.dumps([arm] * 8), encoding="utf-8"
            )
        for order, side in enumerate(("Y", "X"), 1):
            verdict = {
                "better": {str(number): "="},
                "errors": [
                    {
                        "passage": number,
                        "line": 1,
                        "side": side,
                        "quote": "C",
                        "kind": "meaning",
                        "severity": "major",
                    }
                ],
            }
            (tmp_path / f"{bench.VERSION}-{number}-judge{order}.json").write_text(
                json.dumps(verdict), encoding="utf-8"
            )
            bench.report(db, tmp_path, [pair])
            output = capsys.readouterr().out
            if order == 1:
                assert "complete 0 of 1" in output
            else:
                assert "0 0 1 176 0.0 28.41" in output
        pair.first = "B"
        with pytest.raises(ValueError, match="Changed pilot inputs"):
            bench.bind_plan(tmp_path, [pair])
    bench.main(["--data-dir", str(tmp_path), "--engine", "A"])
    assert "[6, 6, 6, 6, 6]" in capsys.readouterr().out


def test_context_pilot_refuses_live_or_redirected_db(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "bench"))
    bench = load_script("bench/context_bench.py")
    monkeypatch.setattr(bench, "__file__", str(tmp_path / "context_bench.py"))
    data = tmp_path / "out" / "copy"
    data.mkdir(parents=True)
    original = tmp_path / "yomiflow.db"
    original.touch()
    path = data / "yomiflow.db"
    path.hardlink_to(original)
    for folder in [data, tmp_path]:
        with pytest.raises(SystemExit, match="2"):
            bench.main(["--data-dir", str(folder), "--pilot", "--budget", "1"])
    path.unlink()
    path.touch()
    assert bench.private_copy(data)
    # The offline candidate cannot silently consume quota or overwrite the original pilot.
    with pytest.raises(SystemExit, match="2"):
        bench.main(["--data-dir", str(data), "--engine", "C2", "--pilot", "--budget", "1"])
    for budget in ("0", "1.01", "nan"):
        with pytest.raises(SystemExit, match="2"):
            bench.main(["--data-dir", str(data), "--pilot", "--budget", budget])
