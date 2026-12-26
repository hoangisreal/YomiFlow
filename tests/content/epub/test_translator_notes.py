"""Translator's notes as EPUB footnotes (ADR-0019): prompt, parse, cap, storage, lock, export,
QA, API and CLI. Off by default, and off must change nothing."""

import hashlib
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lxml import etree
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub
from support.yf_helpers import fixture_volume, translator_responder

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, GlossaryEntry
from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.markup import NS, XHTML, text_of
from yomiflow.engines.lines import (
    TN_MAX_CHARS,
    parse_notes,
    parse_translator_notes,
    translator_note_of,
    with_translator_note,
    without_translator_note,
)
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.qa.line_checks import TN_LONG
from yomiflow.engines.qa.volume_checks import TN_DUP
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.answers import merge_notes
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.parse import ParsedLine, parse_output
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import import_epub, source_file

NO_SLEEP = RetryPolicy(sleep=lambda _: None)
EPUB_TYPE = "{" + NS["epub"] + "}type"


def _set_notes(conn: sqlite3.Connection, vol: int, on: bool) -> None:
    series = repo.get_volume(conn, vol).series_id
    save_bible(conn, series, load_bible(conn, series).model_copy(update={"translator_notes": on}))


def _noting(request: LLMRequest) -> str:
    """The fake translator, plus a note on every line it answers."""
    reply = translator_responder(request)
    if not request.messages[0].content.startswith("TASK: translate"):
        return reply
    return re.sub(r"^\[(\d+)\] (.*)$", r"[\1] \2 ⟦\1#tn|Ghi chú cho đoạn \1.⟧", reply, flags=re.M)


def _translate(db: Path, vol: int, mock: MockProvider) -> None:
    runner = LLMRunner(mock, retry=NO_SLEEP)
    Translator(db, runner=runner, model="mock-model", concurrency=1).translate_volume(vol)


def _notes_by_ordinal(conn: sqlite3.Connection, chapter_id: int) -> dict[int, str | None]:
    segs = repo.list_segments(conn, chapter_id=chapter_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    return {s.ordinal: translator_note_of(trs[s.id].notes) for s in segs if s.id in trs}


# ---------------------------------------------------------------- prompt


def _bible(**kw: object) -> Bible:
    return Bible(
        series="S",
        style_notes="Giữ giọng hài.",
        characters=[Character(id="c1", code="ak", name="Aki", gender="female")],
        glossary=[GlossaryEntry(source="guild hall", target="hội quán")],
        **kw,  # type: ignore[arg-type]
    )


def test_off_sends_the_p2_v5_prompt_byte_for_byte() -> None:
    off = _bible()
    # sha256 of system_prompt() for this bible at main 65149b3 (before the option existed).
    golden = "67c5431e35f97474bf8ac6ce31e8f9f67a84b5d5eb85776f0d0df8e047628137"
    assert hashlib.sha256(prompt.system_prompt(off).encode()).hexdigest() == golden
    assert prompt.prompt_version(off) == "p2-v5"
    # Left out of the JSON while off: the digest (scene checkpoints) is the one it always was.
    assert "translator_notes" not in off.canonical_json()


def test_on_adds_the_notes_section_and_bumps_the_version() -> None:
    on = _bible(translator_notes=True)
    text = prompt.system_prompt(on)
    assert prompt.TRANSLATOR_NOTES_RULES in text
    assert "⟦n#tn|nội dung⟧" in text and "40 từ" in text
    assert prompt.prompt_version(on) == prompt.NOTES_PROMPT_VERSION == "p2-v6"
    assert prompt.PROMPT_VERSION == "p2-v7"
    assert on.digest() != _bible().digest()


# ---------------------------------------------------------------- parse


def test_parse_keeps_notes_out_of_the_text() -> None:
    reply = "\n".join(
        [
            "[1] Xin chào. ⟦1#1|ak>bo⟧ ⟦1#tn|Onigiri: cơm nắm.⟧",
            "[2] Hai. ⟦tn|  ghi   chú không số ⟧",
            "[3] Ba. ⟦3#tn|chưa đóng ngoặc",
            "[4] Bốn.",
            "⟦4#tn|trên dòng riêng⟧",
            "⟦9#tn|đoạn không có trong câu trả lời⟧",
            "[5] Năm. ⟦5#tn|⟧ ⟦5#TN: chữ hoa⟧",
            f"[6] Sáu. ⟦6#tn|{'x' * (TN_MAX_CHARS + 1)}⟧",
        ]
    )
    out = parse_output(reply)
    assert [out[n].text for n in range(1, 7)] == [
        "Xin chào.",
        "Hai.",
        "Ba.",
        "Bốn.",
        "Năm.",
        "Sáu.",
    ]
    notes = {n: (line.tn.text if line.tn else None) for n, line in out.items()}
    assert notes == {
        1: "Onigiri: cơm nắm.",
        2: "ghi chú không số",
        3: None,  # never closed: dropped, and the text stays clean
        4: "trên dòng riêng",
        5: "chữ hoa",  # an empty note does not hide the next one
        6: None,  # runaway
    }
    assert 9 not in out
    assert out[1].notes_text() == "⟦1#1|ak>bo⟧ ⟦1#tn|Onigiri: cơm nắm.⟧"
    # Utterance notes never read a translator's note as one of theirs.
    assert [n.utterance for n in parse_notes(out[1].notes_text())] == [1]


def test_a_note_wrapped_over_lines_never_reaches_the_text() -> None:
    # The second half of a wrapped note starts with a quote: it would read as a continuation
    # of line 3 and print in the book.
    out = parse_output("[3] Ba con mèo. ⟦3#tn|Chơi chữ:\n“Neko” nghĩa là mèo.⟧\n[4] Bốn.")
    assert out[3].text == "Ba con mèo." and out[4].text == "Bốn."
    assert out[3].tn is not None and out[3].tn.text == "Chơi chữ: “Neko” nghĩa là mèo."
    # An unclosed note never joins the numbered lines after it.
    out = parse_output("[3] Ba. ⟦3#tn|chưa đóng\n[4] Bốn. ⟦4#tn|có⟧")
    assert out[3].text == "Ba." and out[3].tn is None
    assert out[4].text == "Bốn." and out[4].tn is not None and out[4].tn.text == "có"


def test_stored_notes_helpers_round_trip() -> None:
    stored = with_translator_note("⟦3#1|a>b⟧", 3, "  Một   ghi chú ⟦lạ⟧ ")
    assert stored == "⟦3#1|a>b⟧ ⟦3#tn|Một ghi chú lạ⟧"
    assert translator_note_of(stored) == "Một ghi chú lạ"
    assert without_translator_note(stored) == "⟦3#1|a>b⟧"
    assert with_translator_note(stored, 3, "") == "⟦3#1|a>b⟧"
    assert with_translator_note(stored, 3, "Khác") == "⟦3#1|a>b⟧ ⟦3#tn|Khác⟧"
    assert parse_translator_notes("không có gì") == {}


def test_a_fix_keeps_the_stored_note_and_never_adds_one() -> None:
    old = "⟦4#1|a>b⟧ ⟦4#tn|Giữ lại⟧"
    fixed = parse_output("[4] Đã sửa. ⟦4#1|a>c⟧ ⟦4#tn|Ghi chú mới của bản sửa⟧")[4]
    assert merge_notes(old, fixed) == "⟦4#1|a>c⟧ ⟦4#tn|Giữ lại⟧"
    assert merge_notes("⟦4#1|a>b⟧", fixed) == "⟦4#1|a>c⟧"
    assert merge_notes("", ParsedLine("x")) == ""


# ---------------------------------------------------------------- engine


def test_off_never_stores_a_note_even_if_the_model_writes_one(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    mock = MockProvider(responder=_noting)
    _translate(db, vol, mock)
    first = mock.calls[0]
    assert prompt.TRANSLATOR_NOTES_RULES not in first.messages[0].content
    for ch in repo.list_chapters(conn, vol):
        assert set(_notes_by_ordinal(conn, ch.id).values()) == {None}
        trs = repo.get_translations(
            conn, [s.id for s in repo.list_segments(conn, chapter_id=ch.id)]
        )
        assert all("⟦" not in t.text and "tn|" not in t.notes for t in trs.values())
    # Off keeps the p2-v5 cache keys: entries written before the option still hit.
    keys = {t.cache_key for t in trs.values() if t.cache_key}
    assert keys and all(repo.cache_get(conn, k) is not None for k in keys)


def test_on_stores_notes_and_caps_them_per_chapter(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    _set_notes(conn, vol, True)
    mock = MockProvider(responder=_noting)
    _translate(db, vol, mock)
    assert prompt.TRANSLATOR_NOTES_RULES in mock.calls[0].messages[0].content
    ch1, ch2 = repo.list_chapters(conn, vol)
    notes = _notes_by_ordinal(conn, ch1.id)
    assert len(notes) == 8
    # Over the cap the earliest lines keep theirs (where the reader first meets the term).
    kept = [o for o, n in notes.items() if n is not None]
    assert kept == list(range(1, prompt.TRANSLATOR_NOTES_PER_CHAPTER + 1))
    assert notes[1] == "Ghi chú cho đoạn 1."
    # The cap is per chapter: chapter 2 starts again.
    assert any(n is not None for n in _notes_by_ordinal(conn, ch2.id).values())
    # The text never carries the note.
    segs = repo.list_segments(conn, chapter_id=ch1.id)
    assert all(
        "⟦" not in t.text for t in repo.get_translations(conn, [s.id for s in segs]).values()
    )


def test_a_hand_edited_line_keeps_its_note_through_a_retranslation(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    _set_notes(conn, vol, True)
    _translate(db, vol, MockProvider(responder=_noting))
    ch1 = repo.list_chapters(conn, vol)[0]
    seg = repo.list_segments(conn, chapter_id=ch1.id)[1]
    repo.set_human_translation(conn, segment_id=seg.id, text="Bản sửa tay.")
    repo.set_translation_notes(
        conn,
        segment_id=seg.id,
        notes=with_translator_note(repo.get_translations(conn, [seg.id])[seg.id].notes, 2, "Tay"),
    )
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    assert tr.human_locked and translator_note_of(tr.notes) == "Tay"

    def other_note(request: LLMRequest) -> str:
        return _noting(request).replace("Ghi chú cho", "Máy viết lại")

    runner = LLMRunner(MockProvider(responder=other_note), retry=NO_SLEEP)
    Translator(db, runner=runner, model="mock-model", concurrency=1).retranslate_scene(seg.scene_id)
    after = repo.get_translations(conn, [seg.id])[seg.id]
    assert after.text == "Bản sửa tay." and translator_note_of(after.notes) == "Tay"
    first = repo.list_segments(conn, chapter_id=ch1.id)[0]
    redone = repo.get_translations(conn, [first.id])[first.id]
    assert translator_note_of(redone.notes) == "Máy viết lại đoạn 1."


# ---------------------------------------------------------------- services, QA, export


@pytest.fixture
def svc(tmp_path: Path) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        for s in repo.list_segments(conn, volume_id=vid):
            repo.write_machine_translation(
                conn,
                segment_id=s.id,
                text="VI·" + s.source_text,
                origin="llm",
                model="m",
                cache_key=None,
            )
    return settings, vid


def _segs(settings: Settings, vid: int) -> list[repo.SegmentRow]:
    with open_db(settings.db_path) as conn:
        return repo.list_segments(conn, volume_id=vid)


def test_notes_are_written_edited_and_deleted_by_hand(svc: tuple[Settings, int]) -> None:
    settings, vid = svc
    seg = _segs(settings, vid)[2]
    view = services.set_translator_note(settings, seg.id, "  Bánh mì: món ăn. ")
    assert view.translator_note == "Bánh mì: món ăn."
    assert view.translation is not None and not view.translation.human_locked  # not a hand edit
    assert view.translation.text == "VI·" + seg.source_text
    view = services.set_translator_note(settings, seg.id, "Sửa lại")
    assert view.translator_note == "Sửa lại"
    assert services.count_translator_notes(settings, vid) == 1
    view = services.set_translator_note(settings, seg.id, None)
    assert view.translator_note is None and services.count_translator_notes(settings, vid) == 0
    with pytest.raises(ValueError, match="quá dài"):
        services.set_translator_note(settings, seg.id, "x" * (TN_MAX_CHARS + 1))


def test_a_hand_edit_after_the_note_keeps_it(svc: tuple[Settings, int]) -> None:
    settings, vid = svc
    seg = _segs(settings, vid)[2]
    services.set_translator_note(settings, seg.id, "Ghi chú.")
    view = services.edit_segment(settings, seg.id, "Bản sửa tay.")
    assert view.translation is not None and view.translation.human_locked
    assert view.translator_note == "Ghi chú."
    # A note on a locked line can still be changed by hand; the lock stays.
    view = services.set_translator_note(settings, seg.id, "Ghi chú khác.")
    assert view.translation is not None and view.translation.human_locked
    assert view.translation.text == "Bản sửa tay." and view.translator_note == "Ghi chú khác."
    assert services.unlock_segment(settings, seg.id).translator_note == "Ghi chú khác."


def test_qa_flags_long_and_repeated_notes_only_while_on(svc: tuple[Settings, int]) -> None:
    settings, vid = svc
    a, b, c = _segs(settings, vid)[1:4]
    services.set_translator_note(settings, a.id, "Bánh mì: món ăn sáng.")
    services.set_translator_note(settings, b.id, "bánh mì: MÓN ĂN SÁNG")
    services.set_translator_note(settings, c.id, " ".join(["chữ"] * 45))

    def codes() -> dict[int, set[str]]:
        with open_db(settings.db_path) as conn:
            found: dict[int, set[str]] = {}
            for i in run_qa(conn, vid):
                if i.segment_id is not None:
                    found.setdefault(i.segment_id, set()).add(i.code)
            return found

    off = codes()
    assert not any(TN_DUP in v or TN_LONG in v for v in off.values())
    services.set_translator_notes(settings, vid, True, revision=None)
    on = codes()
    assert TN_DUP in on.get(b.id, set()) and TN_DUP not in on.get(a.id, set())
    with open_db(settings.db_path) as conn:
        dup = next(i for i in repo.list_qa_issues(conn, volume_id=vid) if i.code == TN_DUP)
    # Named as the editor shows it (chapter and line), not by a database id.
    assert f"ở chương 1 đoạn {a.ordinal}:" in dup.message
    assert TN_LONG in on.get(c.id, set())
    # A recheck of a few lines still judges repeats against the whole volume.
    with open_db(settings.db_path) as conn:
        few = run_qa(conn, vid, segment_ids=[b.id])
    assert [i.code for i in few if i.code == TN_DUP] == [TN_DUP]
    # Removing the first note clears its twin's finding (every noted line is rechecked).
    services.set_translator_note(settings, a.id, "")
    with open_db(settings.db_path) as conn:
        left = repo.list_qa_issues(conn, volume_id=vid)
    assert not [i for i in left if i.code == TN_DUP]


def _doc(book: EpubBook, name: str) -> etree._Element:
    path = next(i.path for i in book.manifest.values() if i.path.endswith(name))
    return book.document(path).getroot()


def test_export_writes_epub3_footnotes(svc: tuple[Settings, int], tmp_path: Path) -> None:
    settings, vid = svc
    segs = _segs(settings, vid)
    services.set_translator_note(settings, segs[1].id, "Ghi chú một.")
    services.set_translator_note(settings, segs[4].id, "Ghi chú hai.")
    services.set_translator_notes(settings, vid, True, revision=None)
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "on.epub", run_epubcheck=False)
    assert report.translator_notes == 2 and not report.validation_warnings
    book = EpubBook.open(tmp_path / "on.epub")
    root = _doc(book, "c1.xhtml")
    refs = [a for a in root.iter(f"{XHTML}a") if a.get(EPUB_TYPE) == "noteref"]
    assert [(a.get("href"), a.get("id"), a.get("class"), a.text) for a in refs] == [
        ("#yf-tn-1", "yf-tnref-1", "yf-noteref", "1"),
        ("#yf-tn-2", "yf-tnref-2", "yf-noteref", "2"),
    ]
    # The mark sits at the end of the translated block, in a superscript.
    sup = refs[0].getparent()
    assert sup is not None and sup.tag == f"{XHTML}sup"
    block = sup.getparent()
    assert block is not None and block[-1] is sup
    assert text_of(block).startswith("VI·")
    asides = [el for el in root.iter(f"{XHTML}aside") if el.get(EPUB_TYPE) == "footnote"]
    assert [(el.get("id"), el.get("class")) for el in asides] == [
        ("yf-tn-1", "yf-tn"),
        ("yf-tn-2", "yf-tn"),
    ]
    assert text_of(asides[0]) == "1. Ghi chú một."
    back = asides[0].find(f".//{XHTML}a")
    assert back is not None and back.get("href") == "#yf-tnref-1"
    body = root.find(f"{XHTML}body")
    assert body is not None and asides[0].getparent() is body[-1]  # collected at the end
    ids = [el.get("id") for el in root.iter() if isinstance(el.tag, str) and el.get("id")]
    assert len(ids) == len(set(ids))
    css = [i for i in book.manifest.values() if i.path.endswith("yomiflow-notes.css")]
    assert len(css) == 1 and css[0].media_type == "text/css"
    assert b"font-size" in book.read_bytes(css[0].path)
    links = [ln.get("href") for ln in root.iter(f"{XHTML}link")]
    assert any(h and h.endswith("yomiflow-notes.css") for h in links)


def test_export_is_unchanged_when_off_or_without_notes(
    svc: tuple[Settings, int], tmp_path: Path
) -> None:
    settings, vid = svc
    with open_db(settings.db_path) as conn:
        export_volume(conn, vid, tmp_path / "plain.epub", run_epubcheck=False)
    services.set_translator_note(settings, _segs(settings, vid)[1].id, "Ghi chú.")
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "off.epub", run_epubcheck=False)
    assert report.translator_notes == 0
    services.set_translator_notes(settings, vid, True, revision=None)
    services.set_translator_note(settings, _segs(settings, vid)[1].id, None)
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "on-empty.epub", run_epubcheck=False)
    assert report.translator_notes == 0
    plain = EpubBook.open(tmp_path / "plain.epub")
    for other in ("off.epub", "on-empty.epub"):
        book = EpubBook.open(tmp_path / other)
        assert book.names() == plain.names()
        for name in plain.names():
            assert book.read_bytes(name) == plain.read_bytes(name), (other, name)


def test_footnote_ids_never_clash_with_the_books_own(tmp_path: Path) -> None:
    """A book with its own footnotes, ids that look like ours and a stylesheet of our name."""
    from support.epub_builder import Resource

    body = """<h1>Chapter One</h1>
<p id="yf-tn-1">The morning was quiet.<a epub:type="noteref" href="#fn1" id="yf-tnref-2">1</a></p>
<p>“Good morning,” said Rin.</p>
<aside epub:type="footnote" id="fn1"><p>A note the author wrote.</p></aside>"""
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    clash = Resource("yomiflow-notes.css", "text/css", b"p { color: red; }", "yf-tn-css")
    epub = build_epub(
        tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", body)], resources=[clash]
    )
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        segs = repo.list_segments(conn, volume_id=vid)
        for s in segs:
            repo.write_machine_translation(
                conn,
                segment_id=s.id,
                text="VI·" + s.source_text,
                origin="llm",
                model="m",
                cache_key=None,
            )
    services.set_translator_notes(settings, vid, True, revision=None)
    for s in segs:  # the author's own footnote is a line too: it may carry a note as well
        services.set_translator_note(settings, s.id, f"Ghi chú {s.ordinal}.")
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "out.epub", run_epubcheck=False)
    assert report.translator_notes == len(segs) and not report.validation_warnings
    book = EpubBook.open(tmp_path / "out.epub")
    root = _doc(book, "c1.xhtml")
    ids = [el.get("id") for el in root.iter() if isinstance(el.tag, str) and el.get("id")]
    assert len(ids) == len(set(ids))
    refs = [a for a in root.iter(f"{XHTML}a") if a.get("class") == "yf-noteref"]
    # Every mark points at an aside of ours, and its aside points back at it.
    for ref in refs:
        href = ref.get("href")
        assert href is not None
        target = next(el for el in root.iter() if el.get("id") == href[1:])
        assert target.get("class") == "yf-tn" and target.get(EPUB_TYPE) == "footnote"
        back = target.find(f".//{XHTML}a")
        assert back is not None and back.get("href") == f"#{ref.get('id')}"
    assert "yf-tn-1" not in {r.get("href", "")[1:] for r in refs}
    # The book's own stylesheet of that name is left alone; ours gets another name and id.
    css = sorted(i.path for i in book.manifest.values() if "yomiflow-notes" in i.path)
    assert css == ["OEBPS/yomiflow-notes-2.css", "OEBPS/yomiflow-notes.css"]
    assert book.read_bytes(css[1]) == b"p { color: red; }"
    assert any(
        (ln.get("href") or "").endswith("yomiflow-notes-2.css") for ln in root.iter(f"{XHTML}link")
    )
    assert len({i.id for i in book.manifest.values()}) == len(book.manifest)


def test_epub2_books_get_plain_links(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        seg = repo.list_segments(conn, volume_id=vid)[1]
        repo.write_machine_translation(
            conn, segment_id=seg.id, text="VI", origin="llm", model="m", cache_key=None
        )
    services.set_translator_note(settings, seg.id, "Ghi chú.")
    services.set_translator_notes(settings, vid, True, revision=None)
    with open_db(settings.db_path) as conn:
        path = source_file(repo.get_volume(conn, vid).source_path, settings.books_dir)
    book = EpubBook.open(path)
    book.opf.getroot().set("version", "2.0")
    book._opf_dirty = True
    book.save(path)
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "v2.epub", run_epubcheck=False)
    assert report.translator_notes == 1
    # The book is edited, not converted: it stays the EPUB 2 it was (docs/SUPPORT.md).
    assert EpubBook.open(tmp_path / "v2.epub").opf.getroot().get("version") == "2.0"
    data = EpubBook.open(tmp_path / "v2.epub").read_bytes(
        next(n for n in EpubBook.open(tmp_path / "v2.epub").names() if n.endswith("c1.xhtml"))
    )
    assert b"epub:type" not in data and b"<aside" not in data
    assert b'href="#yf-tn-1"' in data and b'id="yf-tn-1"' in data


# ---------------------------------------------------------------- API and CLI


def test_api_toggle_and_note_routes(svc: tuple[Settings, int]) -> None:
    settings, vid = svc
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    view = client.get(f"/api/v1/volumes/{vid}/bible").json()
    assert view["bible"].get("translator_notes", False) is False
    url = f"/api/v1/volumes/{vid}/bible/translator-notes"
    saved = client.put(url, json={"enabled": True, "revision": view["revision"]})
    assert saved.status_code == 200 and saved.json()["translator_notes"] is True
    stale = client.put(url, json={"enabled": False, "revision": view["revision"]})
    assert stale.status_code == 409
    assert (
        client.put(
            f"/api/v1/volumes/{vid + 99}/bible/translator-notes",
            json={"enabled": True, "revision": "x"},
        ).status_code
        == 404
    )

    sid = _segs(settings, vid)[1].id
    put = client.put(f"/api/v1/segments/{sid}/note", json={"text": "Ghi chú."})
    assert put.status_code == 200 and put.json()["translator_note"] == "Ghi chú."
    listed = client.get(f"/api/v1/volumes/{vid}/segments").json()
    assert [v["translator_note"] for v in listed if v["segment"]["id"] == sid] == ["Ghi chú."]
    gone = client.delete(f"/api/v1/segments/{sid}/note")
    assert gone.status_code == 200 and gone.json()["translator_note"] is None
    assert client.put("/api/v1/segments/99999/note", json={"text": "x"}).status_code == 404
    assert client.delete("/api/v1/segments/99999/note").status_code == 404
    long = client.put(f"/api/v1/segments/{sid}/note", json={"text": "x" * (TN_MAX_CHARS + 1)})
    assert long.status_code == 422 and long.json()["code"] == "translator_note_too_long"


def test_api_refuses_a_note_on_an_untranslated_line(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        sid = repo.list_segments(conn, volume_id=vid)[0].id
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    reply = client.put(f"/api/v1/segments/{sid}/note", json={"text": "x"})
    assert reply.status_code == 422 and reply.json()["code"] == "translator_note_untranslated"


def test_cli_turns_notes_on_and_off(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = str(tmp_path / "d")
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY)])
    assert cli.main(["--data-dir", data, "import", str(epub), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main(["--data-dir", data, "translator-notes", "1"]) == 0
    assert "chú thích của người dịch: tắt; 0 đoạn" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "translator-notes", "1", "on"]) == 0
    assert "chú thích của người dịch: bật" in capsys.readouterr().out
    assert cli.main(["--data-dir", data, "--json", "translator-notes", "1", "off"]) == 0
    last = capsys.readouterr().out.strip().splitlines()[-1]
    assert '"translator_notes":false' in last.replace(" ", "")
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", data, "translator-notes", "1", "maybe"])


# ---------------------------------------------------------------- review fixes


def test_a_failed_line_keeps_its_note_and_it_counts_toward_the_cap(tmp_path: Path) -> None:
    """A line the retranslation could not redo keeps its stored note (stale text and all), so
    that note still takes a place under the chapter's cap."""
    db, conn, vol = fixture_volume(tmp_path)
    _set_notes(conn, vol, True)
    _translate(db, vol, MockProvider(responder=_noting))
    ch1 = repo.list_chapters(conn, vol)[0]
    segs = {s.ordinal: s for s in repo.list_segments(conn, chapter_id=ch1.id)}
    for o in (6, 7):  # hand-written notes beyond the cap: never dropped by a machine run
        tr = repo.get_translations(conn, [segs[o].id])[segs[o].id]
        repo.set_translation_notes(
            conn, segment_id=segs[o].id, notes=with_translator_note(tr.notes, o, f"Tay {o}")
        )
    assert [o for o, n in _notes_by_ordinal(conn, ch1.id).items() if n] == [1, 2, 3, 4, 5, 6, 7]

    def drops_line_2(request: LLMRequest) -> str:
        return re.sub(r"^\[2\] .*$\n?", "", _noting(request), flags=re.M)

    runner = LLMRunner(MockProvider(responder=drops_line_2), retry=NO_SLEEP)
    Translator(db, runner=runner, model="mock-model", concurrency=1).retranslate_scene(
        segs[2].scene_id
    )
    assert repo.get_translations(conn, [segs[2].id])[segs[2].id].flag == "stale"
    noted = [o for o, n in _notes_by_ordinal(conn, ch1.id).items() if n]
    # 2 (kept, not redone), 5, 6, 7 are stored: one place is left, for line 1.
    assert noted == [1, 2, 5, 6, 7]


def test_the_cap_holds_on_resume_and_a_second_resume_changes_nothing(tmp_path: Path) -> None:
    """Scene 1 fails, later scenes take their notes; the resumed scene gets only what is left
    under the cap, earliest line first, and resuming again rewrites nothing."""
    db, conn, vol = fixture_volume(tmp_path)
    _set_notes(conn, vol, True)
    ch1 = repo.list_chapters(conn, vol)[0]

    def fails_scene_1(request: LLMRequest) -> str:
        last = request.messages[-1].content
        if request.messages[0].content.startswith("TASK: translate") and (
            last.startswith("Cảnh 1.") or not last.startswith("Cảnh")
        ):
            return "Xin lỗi, tôi không dịch được."  # scene 1 and its repair rounds
        return _noting(request)

    _translate(db, vol, MockProvider(responder=fails_scene_1))
    first = _notes_by_ordinal(conn, ch1.id)
    first_scene = repo.list_scenes(conn, ch1.id)[0].id
    segs = repo.list_segments(conn, chapter_id=ch1.id)
    scene_1 = {s.ordinal for s in segs if s.scene_id == first_scene}
    assert scene_1 and not scene_1 & set(first)  # scene 1 was not translated
    later = [o for o, n in first.items() if n]
    assert 0 < len(later) < prompt.TRANSLATOR_NOTES_PER_CHAPTER

    _translate(db, vol, MockProvider(responder=_noting))
    resumed = _notes_by_ordinal(conn, ch1.id)
    kept = [o for o, n in resumed.items() if n]
    room = prompt.TRANSLATOR_NOTES_PER_CHAPTER - len(later)
    assert kept == sorted([*sorted(scene_1)[:room], *later])
    assert len(kept) == prompt.TRANSLATOR_NOTES_PER_CHAPTER

    _translate(db, vol, MockProvider(responder=_noting))
    assert _notes_by_ordinal(conn, ch1.id) == resumed


def test_editing_a_note_does_not_make_refine_redo_the_scene(svc: tuple[Settings, int]) -> None:
    from yomiflow.engines.translate.answers import draft_hash

    settings, vid = svc
    seg = _segs(settings, vid)[2]
    with open_db(settings.db_path) as conn:
        before = draft_hash(conn, seg.scene_id)
    services.set_translator_note(settings, seg.id, "Ghi chú.")
    with open_db(settings.db_path) as conn:
        assert draft_hash(conn, seg.scene_id) == before


def test_placeholders_never_reach_a_note(svc: tuple[Settings, int]) -> None:
    out = parse_output("[1] Một. ⟦1#tn|Chữ <t1>onigiri</t1> là cơm nắm.⟧")
    assert out[1].tn is not None and out[1].tn.text == "Chữ onigiri là cơm nắm."
    settings, vid = svc
    sid = _segs(settings, vid)[1].id
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    reply = client.put(f"/api/v1/segments/{sid}/note", json={"text": "a <t1>b</t1>"})
    assert reply.status_code == 422 and reply.json()["code"] == "translator_note_placeholder"
    assert services.count_translator_notes(settings, vid) == 0


def test_notes_on_a_long_paragraph_split_in_runs_sit_after_their_own_run(tmp_path: Path) -> None:
    from yomiflow.content.segment.structure import SEGMENT_MAX_CHARS

    sentence = "The road went on and on under the grey sky of the north. "
    first = sentence * (SEGMENT_MAX_CHARS // len(sentence))
    body = f"<h1>Chapter One</h1>\n<p>{first}Then it ended at the sea.</p>"
    settings = Settings(data_dir=tmp_path / "data").all_on("echo")
    settings.ensure_dirs()
    epub = build_epub(tmp_path / "b.epub", [Chapter("c1.xhtml", "Chapter One", body)])
    with open_db(settings.db_path) as conn:
        vid = import_epub(conn, epub, books_dir=settings.books_dir, series="Fixture")
        runs = [s for s in repo.list_segments(conn, volume_id=vid) if s.kind == "text"]
        assert len(runs) >= 2  # one <p>, several segments
        for s in runs:
            repo.write_machine_translation(
                conn,
                segment_id=s.id,
                text=f"VI{s.ordinal}.",
                origin="llm",
                model="m",
                cache_key=None,
            )
    services.set_translator_notes(settings, vid, True, revision=None)
    for s in runs:
        services.set_translator_note(settings, s.id, f"Ghi chú {s.ordinal}.")
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "out.epub", run_epubcheck=False)
    assert report.translator_notes == len(runs) and not report.validation_warnings
    root = _doc(EpubBook.open(tmp_path / "out.epub"), "c1.xhtml")
    para = next(p for p in root.iter(f"{XHTML}p") if "VI" in text_of(p))
    text = "".join(str(t) for t in para.itertext())
    # Each mark follows its own run's text, before the next run starts.
    expected = "".join(f"VI{s.ordinal}.{n}" for n, s in enumerate(runs, start=1))
    assert text.replace(" ", "") == expected


def test_control_chars_in_notes_are_stripped_before_export(
    svc: tuple[Settings, int], tmp_path: Path
) -> None:
    settings, vid = svc
    seg = _segs(settings, vid)[1]
    services.set_translator_notes(settings, vid, True, revision=None)
    services.set_translator_note(settings, seg.id, "Cơm\x07 nắm\x00 ngon\ufffe.")
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "clean.epub", run_epubcheck=False)
    assert report.translator_notes == 1 and not report.validation_warnings
    raw = _doc(EpubBook.open(tmp_path / "clean.epub"), "c1.xhtml")
    assert "Cơm nắm ngon." in text_of(raw)


def test_unclosed_multiline_note_never_leaks_quoted_continuation() -> None:
    reply = "[3] Ba con mèo. ⟦3#tn|Chơi chữ:\n“Neko” nghĩa là mèo.\n[4] Bốn."
    out = parse_output(reply)
    assert out[3].text == "Ba con mèo." and out[4].text == "Bốn."
    stray = "[3] Ba. ⟦3#tn|Dòng 1\n[4] Bốn.⟧"
    out2 = parse_output(stray)
    assert out2[3].text == "Ba." and out2[4].text == "Bốn."


def test_cache_hit_enforces_per_chapter_note_cap(tmp_path: Path) -> None:
    db, conn, vol = fixture_volume(tmp_path)
    _set_notes(conn, vol, True)
    ch1 = repo.list_chapters(conn, vol)[0]
    _translate(db, vol, MockProvider(responder=_noting))
    segs = repo.list_segments(conn, chapter_id=ch1.id)
    # Remove scene turns & translations for scene 1 (its cache rows still hold notes), then add
    # manual notes on other lines until 4 notes already exist outside scene 1.
    scene1 = [s for s in segs if s.scene_id == segs[0].scene_id]
    rest = [s for s in segs if s.scene_id != segs[0].scene_id]
    for s in scene1:
        conn.execute("DELETE FROM translation WHERE segment_id = ?", (s.id,))
    conn.execute("DELETE FROM scene_turn WHERE scene_id = ?", (segs[0].scene_id,))
    kept = 0
    for s in rest:
        tr = repo.get_translations(conn, [s.id]).get(s.id)
        if kept < 4 and tr is not None:
            note = with_translator_note(tr.notes, s.ordinal, f"Tay {kept}.")
            repo.set_translation_notes(conn, segment_id=s.id, notes=note)
            kept += 1
        elif tr is not None:
            repo.set_translation_notes(
                conn, segment_id=s.id, notes=without_translator_note(tr.notes)
            )
    assert kept == 4
    # Re-translate: scene 1 hits translation_cache (0 LLM calls) and gets only 1 remaining note.
    provider = MockProvider(responder=_noting)
    _translate(db, vol, provider)
    assert provider.calls == []
    kept_notes = [n for n in _notes_by_ordinal(conn, ch1.id).values() if n]
    assert len(kept_notes) == prompt.TRANSLATOR_NOTES_PER_CHAPTER


def test_bilingual_export_keeps_translator_notes_on_vietnamese_only(
    svc: tuple[Settings, int], tmp_path: Path
) -> None:
    from yomiflow.content.epub.bilingual import SRC_CLASS

    settings, vid = svc
    seg = _segs(settings, vid)[1]
    services.set_translator_notes(settings, vid, True, revision=None)
    services.set_translator_note(settings, seg.id, "Chú thích thử.")
    with open_db(settings.db_path) as conn:
        report = export_volume(conn, vid, tmp_path / "bi.epub", run_epubcheck=False, bilingual=True)
    assert report.translator_notes == 1 and report.bilingual_pairs >= 1
    assert not report.validation_warnings
    root = _doc(EpubBook.open(tmp_path / "bi.epub"), "c1.xhtml")
    for src in root.iter():
        if isinstance(src.tag, str) and SRC_CLASS in (src.get("class") or "").split():
            assert "yf-noteref" not in etree.tostring(src, encoding="unicode")
    refs = [a for a in root.iter(f"{XHTML}a") if "yf-noteref" in (a.get("class") or "").split()]
    assert len(refs) == 1
    # Translator's note aside itself stays Vietnamese-only (not doubled by bilingual export).
    asides = [el for el in root.iter(f"{XHTML}aside") if "yf-tn" in (el.get("class") or "").split()]
    assert len(asides) == 1 and len(asides[0].findall(f"{XHTML}p")) == 1
