"""Notebook stats and shared term sets (ADR-0014)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, GlossaryEntry
from yomiflow.content.bible.termsets import (
    TermsetError,
    merge_terms,
    read_termset,
    termset_path,
    write_termset,
)
from yomiflow.content.bible.usage import nested_names
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub


def _setup(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "C", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S")
        vol = repo.get_volume(conn, vid)
        bible = load_bible(conn, vol.series_id)
        bible.characters = [
            Character(id="rin", name="Rin", name_vi="Rin"),
            Character(id="tomo", name="Tomo", aliases=["Tomo-chan"]),
        ]
        bible.glossary = [
            GlossaryEntry(source="guild hall", target="hội quán", status="confirmed"),
            GlossaryEntry(source="dragon", target="rồng"),
        ]
        save_bible(conn, vol.series_id, bible)
        segs = {s.plain_text: s for s in repo.list_segments(conn, volume_id=vid)}
        hall = segs["The guild hall smelled of bread."]
        repo.write_machine_translation(
            conn,
            segment_id=hall.id,
            text="Sảnh bang hội thơm mùi bánh mì.",
            origin="llm",
            model="m",
            cache_key="k",
        )
    return settings, vid


def test_usage_counts_lines_per_entry_and_missing_targets(tmp_path: Path) -> None:
    settings, vid = _setup(tmp_path)
    by_key = {e.key: e for e in services.notebook_usage(settings, vid).entries}
    assert by_key["rin"].hits == 2  # "said Rin", "Rin said"; "Rin" in no other line
    assert by_key["tomo"].hits == 2 and by_key["tomo"].missing is None
    assert (by_key["guild hall"].hits, by_key["guild hall"].missing) == (1, 1)
    assert (by_key["dragon"].hits, by_key["dragon"].missing) == (0, 0)
    lines = services.notebook_lines(settings, vid, "term", "guild hall", limit=10)
    assert [ln.text for ln in lines] == ["Sảnh bang hội thơm mùi bánh mì."]
    with pytest.raises(NotFoundError):
        services.notebook_lines(settings, vid, "term", "nope", limit=10)


def test_names_count_on_word_boundaries_only() -> None:
    bible = Bible(series="S", characters=[Character(id="kei", name="Kei")])
    from yomiflow.content.bible.usage import usage
    from yomiflow.infra.store.repo import SegmentRow

    def seg(i: int, text: str) -> SegmentRow:
        return SegmentRow(
            id=i,
            volume_id=1,
            chapter_id=1,
            scene_id=1,
            ordinal=i,
            doc_path="c",
            doc_index=i,
            kind="p",
            source_text=text,
            plain_text=text,
            source_hash="h",
        )

    rows = usage(bible, [seg(1, "Keiko ran."), seg(2, "KEI ran."), seg(3, "Okei.")], {})
    assert rows[0].hits == 1


def test_nested_names_across_entries_but_not_aliases() -> None:
    bible = Bible(
        series="S",
        characters=[
            Character(id="kei", name="Kei", aliases=["Kei-chan"]),
            Character(id="aoi", name="Aoi"),
        ],
        glossary=[
            GlossaryEntry(source="Kei Academy", target="Học viện Kei"),
            GlossaryEntry(source="Sun", target="Mặt trời"),
            GlossaryEntry(source="Sunday", target="Chủ nhật"),  # not on a word boundary
        ],
    )
    found = {(n.inner, n.outer) for n in nested_names(bible)}
    assert found == {("Kei", "Kei Academy")}


def test_termset_round_trip_and_add_only_merge(tmp_path: Path) -> None:
    path = termset_path(tmp_path, "trường học")
    write_termset(path, [GlossaryEntry(source="homeroom", target="sinh hoạt lớp", note="n")])
    path.write_text(
        chr(0xFEFF)  # Excel's BOM
        + "Source,Target,Note\nhomeroom,sinh hoạt lớp,n\nHOMEROOM,dup,\nclub,câu lạc bộ,\n,x,\n",
        encoding="utf-8",
    )
    entries = read_termset(path)
    assert [(e.source, e.target, e.status) for e in entries] == [
        ("homeroom", "sinh hoạt lớp", "confirmed"),
        ("club", "câu lạc bộ", "confirmed"),
    ]
    bible = Bible(series="S", glossary=[GlossaryEntry(source="Club", target="CLB")])
    merged = merge_terms(bible, entries)
    assert merged.added == ["homeroom"] and merged.skipped == ["club"]
    assert [g.target for g in bible.glossary] == ["CLB", "sinh hoạt lớp"]  # never overwritten


@pytest.mark.parametrize(
    "name", ["../x", "a/b", "a\\b", "", ".hidden", "x" * 70, "NUL", "con.txt", "COM1", "lpt9."]
)
def test_termset_names_cannot_escape_the_folder(tmp_path: Path, name: str) -> None:
    with pytest.raises(TermsetError):
        termset_path(tmp_path, name)


def test_a_termset_without_the_header_is_refused(tmp_path: Path) -> None:
    path = termset_path(tmp_path, "bad")
    path.parent.mkdir(parents=True)
    path.write_text("a,b\nc,d\n", encoding="utf-8")
    with pytest.raises(TermsetError, match="source,target"):
        read_termset(path)


def test_api_usage_lines_and_termsets(tmp_path: Path) -> None:
    settings, vid = _setup(tmp_path)
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    usage = client.get(f"/api/v1/volumes/{vid}/bible/usage")
    assert usage.status_code == 200 and len(usage.json()["entries"]) == 4
    lines = client.get(f"/api/v1/volumes/{vid}/bible/usage/lines?kind=character&key=rin")
    assert lines.status_code == 200 and len(lines.json()) == 2
    assert client.get(f"/api/v1/volumes/{vid}/bible/usage/lines?kind=term&key=x").status_code == 404
    assert client.get("/api/v1/volumes/999/bible/usage").status_code == 404

    exported = client.post(f"/api/v1/volumes/{vid}/termsets/chung/export")
    assert exported.status_code == 201 and exported.json()["entries"] == 2
    assert client.post(f"/api/v1/volumes/{vid}/termsets/chung/export").status_code == 409
    assert client.get("/api/v1/termsets").json() == [{"name": "chung", "entries": 2}]
    write_termset(
        termset_path(settings.data_dir, "chung"),
        [
            GlossaryEntry(source="dragon", target="long"),
            GlossaryEntry(source="sword", target="kiếm"),
        ],
    )
    imported = client.post(f"/api/v1/volumes/{vid}/termsets/chung/import").json()
    assert imported["added"] == ["sword"] and imported["skipped"] == ["dragon"]
    bible = client.get(f"/api/v1/volumes/{vid}/bible").json()
    assert bible["revision"] == imported["revision"]
    targets = {g["source"]: g["target"] for g in bible["bible"]["glossary"]}
    assert targets["dragon"] == "rồng" and targets["sword"] == "kiếm"
    assert client.post(f"/api/v1/volumes/{vid}/termsets/missing/import").status_code == 404
    assert client.post(f"/api/v1/volumes/{vid}/termsets/..%2Fx/import").status_code in (404, 422)


def test_cli_notebook(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings, vid = _setup(tmp_path)
    data = ["--data-dir", str(settings.data_dir)]
    assert cli.main([*data, "notebook", str(vid)]) == 0
    out = capsys.readouterr().out
    assert "guild hall: 1 dòng, 1 thiếu “hội quán”" in out
    assert cli.main([*data, "notebook", str(vid), "lines", "term", "guild hall"]) == 0
    assert "Sảnh bang hội" in capsys.readouterr().out
    assert cli.main([*data, "notebook", str(vid), "export", "s1"]) == 0
    assert cli.main([*data, "notebook", str(vid), "export", "s1"]) == 2
    assert cli.main([*data, "notebook", str(vid), "import", "s1"]) == 0
    assert "0 added, 2 already" in capsys.readouterr().out
    assert cli.main([*data, "notebook", str(vid), "termsets"]) == 0
    assert "s1: 2" in capsys.readouterr().out


def test_cli_action_before_the_volume_also_works(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Trial 2026-12-18: the help said "usage (default)", so `notebook usage 1` was typed and
    # failed with argparse's English "invalid int value".
    settings, vid = _setup(tmp_path)
    data = ["--data-dir", str(settings.data_dir)]
    assert cli.main([*data, "notebook", "usage", str(vid)]) == 0
    assert "guild hall: 1 dòng" in capsys.readouterr().out
    assert cli.main([*data, "notebook", str(vid), "usage"]) == 0
    assert "guild hall: 1 dòng" in capsys.readouterr().out
    assert cli.main([*data, "notebook", "termsets", str(vid)]) == 0
    assert cli.main([*data, "rules", "list", str(vid)]) == 0
    assert cli.main([*data, "style", "list", str(vid)]) == 0
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(["notebook", "--help"])
    assert "yomiflow notebook VOLUME_ID [usage|lines" in capsys.readouterr().out


def test_a_non_utf8_termset_is_reported_not_a_crash(tmp_path: Path) -> None:
    # Excel's plain "CSV" on Windows is cp1252: listing must not 500, importing explains.
    path = termset_path(tmp_path, "excel")
    path.parent.mkdir(parents=True)
    path.write_bytes("source,target\nCafé,quán\n".encode("cp1252"))
    with pytest.raises(TermsetError, match="UTF-8"):
        read_termset(path)
    from yomiflow.content.bible.termsets import list_termsets

    assert [(t.name, t.entries) for t in list_termsets(tmp_path)] == [("excel", -1)]


def test_formula_like_cells_are_quoted_for_spreadsheets_and_round_trip(tmp_path: Path) -> None:
    path = termset_path(tmp_path, "f")
    entries = [GlossaryEntry(source="-kun", target="=HYPERLINK(1)", note="@x")]
    write_termset(path, entries)
    assert "'-kun,'=HYPERLINK(1),'@x" in path.read_text(encoding="utf-8")
    back = read_termset(path)[0]
    assert (back.source, back.target, back.note) == ("-kun", "=HYPERLINK(1)", "@x")
