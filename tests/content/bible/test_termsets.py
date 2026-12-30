"""Shared CSV term sets: validation, formula round-trip, errors and non-destructive merge."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from yomiflow.content.bible import termsets
from yomiflow.content.bible.model import Bible, GlossaryEntry
from yomiflow.shared.errors import code_of


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("school-terms", True),
        ("LN Fantasy 1.0", True),
        ("", False),
        ("../escape", False),
        ("a/b", False),
        ("trailing.", False),
        (".hidden", False),
        ("CON", False),
        ("nul.csv", False),
        ("COM1", False),
        ("LPT¹", False),
    ],
)
def test_valid_name_rejects_path_traversal_and_windows_device_names(
    name: str, expected: bool
) -> None:
    assert termsets.valid_name(name) is expected


def test_termset_path_rejects_bad_name_with_code(tmp_path: Path) -> None:
    with pytest.raises(termsets.TermsetError) as err:
        termsets.termset_path(tmp_path, "../evil")
    assert _code(err.value) == "termset_bad_name"
    assert termsets.termset_path(tmp_path, "magic.csv") == tmp_path / "termsets" / "magic.csv"


def test_termset_csv_round_trip_protects_spreadsheet_formulas_and_normalizes_nfc(
    tmp_path: Path,
) -> None:
    path = termsets.termset_path(tmp_path, "formulas")
    entries = [
        GlossaryEntry(source="=SUM(A1)", target="+bonus", note="@mention"),
        GlossaryEntry(source="-dash", target=unicodedata.normalize("NFD", "Cà phê"), note="note"),
    ]
    termsets.write_termset(path, entries)
    raw = path.read_text(encoding="utf-8")
    # Every formula-leading cell is quoted on disk so Excel never executes it.
    assert "'=SUM(A1)" in raw and "'+bonus" in raw and "'@mention" in raw and "'-dash" in raw

    loaded = termsets.read_termset(path)
    assert [(e.source, e.target, e.note, e.status) for e in loaded] == [
        ("=SUM(A1)", "+bonus", "@mention", "confirmed"),
        ("-dash", "Cà phê", "note", "confirmed"),
    ]


def test_read_termset_handles_bom_dedup_empty_rows_and_all_error_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Missing file
    with pytest.raises(termsets.TermsetError) as missing:
        termsets.read_termset(tmp_path / "nope.csv")
    assert _code(missing.value) == "termset_missing"

    # Oversized file
    big = tmp_path / "big.csv"
    big.write_text("source,target\na,b\n", encoding="utf-8")
    monkeypatch.setattr(termsets, "MAX_BYTES", 5)
    with pytest.raises(termsets.TermsetError) as too_big:
        termsets.read_termset(big)
    assert _code(too_big.value) == "termset_too_large"
    monkeypatch.undo()

    # Bad header
    bad_hdr = tmp_path / "bad_hdr.csv"
    bad_hdr.write_text("english,vietnamese\nHi,Chào\n", encoding="utf-8")
    with pytest.raises(termsets.TermsetError) as hdr:
        termsets.read_termset(bad_hdr)
    assert _code(hdr.value) == "termset_bad_header"

    # Non-UTF-8 bytes
    latin = tmp_path / "latin.csv"
    latin.write_bytes(b"source,target\ncaf\xe9,c\xe0 ph\xea\n")
    with pytest.raises(termsets.TermsetError) as not_utf8:
        termsets.read_termset(latin)
    assert _code(not_utf8.value) == "termset_not_utf8"

    # Malformed CSV: field exceeding csv.field_size_limit triggers csv.Error
    import csv

    broken_csv = tmp_path / "broken.csv"
    broken_csv.write_text("source,target\n" + "a" * 40 + ",c\n", encoding="utf-8")
    prev_limit = csv.field_size_limit(10)
    try:
        with pytest.raises(termsets.TermsetError) as bad_csv:
            termsets.read_termset(broken_csv)
    finally:
        csv.field_size_limit(prev_limit)
    assert _code(bad_csv.value) == "termset_bad_csv"

    # UTF-8 BOM, uppercase header, blank rows and case-insensitive duplicates
    bom = tmp_path / "bom.csv"
    bom.write_bytes(
        "SOURCE,TARGET,NOTE\n,ignored\nGuild,Hội quán,first\nguild,duplicate,second\n".encode(
            "utf-8-sig"
        )
    )
    rows = termsets.read_termset(bom)
    assert [(r.source, r.target, r.note) for r in rows] == [("Guild", "Hội quán", "first")]


def test_list_termsets_marks_corrupt_files_and_merge_never_overwrites(tmp_path: Path) -> None:
    assert termsets.list_termsets(tmp_path) == []
    good = termsets.termset_path(tmp_path, "alpha")
    termsets.write_termset(good, [GlossaryEntry(source="Mana", target="Ma lực")])
    corrupt = termsets.termset_path(tmp_path, "zeta")
    corrupt.write_text("wrong_header\nx\n", encoding="utf-8")

    listed = termsets.list_termsets(tmp_path)
    assert [(i.name, i.entries) for i in listed] == [("alpha", 1), ("zeta", -1)]

    bible = Bible(series="S", glossary=[GlossaryEntry(source="mana", target="Ma năng")])
    incoming = [
        GlossaryEntry(source="Mana", target="Ma lực"),
        GlossaryEntry(source="Guild", target="Hội"),
    ]
    res = termsets.merge_terms(bible, incoming)
    assert res.added == ["Guild"] and res.skipped == ["Mana"]
    assert {g.source: g.target for g in bible.glossary} == {"mana": "Ma năng", "Guild": "Hội"}


def test_a_term_set_keeps_the_other_names_of_a_term(tmp_path: Path) -> None:
    path = termsets.termset_path(tmp_path, "school")
    council = GlossaryEntry(source="Student Council", aliases=["生徒会"], target="Hội học sinh")
    termsets.write_termset(path, [council])
    loaded = termsets.read_termset(path)
    assert [(e.source, e.aliases) for e in loaded] == [("Student Council", ["生徒会"])]
    # The notebook has it under its other name already: nothing to add.
    bible = Bible(series="S", glossary=[GlossaryEntry(source="生徒会", target="Hội học sinh")])
    assert termsets.merge_terms(bible, loaded).skipped == ["Student Council"]
    termsets.write_termset(path, [council.model_copy(update={"aliases": []})])
    assert path.read_text(encoding="utf-8").splitlines()[0] == "source,target,note"


def test_a_phrase_kept_as_it_is_stays_one_through_a_term_set(tmp_path: Path) -> None:
    """As an ordinary term it would be shared, and sent to the model that edits the notebook."""
    path = termsets.termset_path(tmp_path, "kept")
    kept = GlossaryEntry(source="Per aspera", target="Per aspera", category="keep")
    gate = GlossaryEntry(source="Moon Gate", target="Cổng Trăng", category="place")
    termsets.write_termset(path, [kept, gate])
    loaded = termsets.read_termset(path)
    assert [(e.source, e.category) for e in loaded] == [
        ("Per aspera", "keep"),
        ("Moon Gate", "term"),
    ]
