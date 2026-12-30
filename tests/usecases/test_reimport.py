"""Reimport a volume (its source or a Sigil-fixed EPUB), keeping translations, locks."""

import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

import pytest
from support.epub_builder import Chapter, build_epub
from support.yf_helpers import translator_responder

from yomiflow.content.bible.io import save_bible
from yomiflow.content.bible.model import Bible, GlossaryEntry
from yomiflow.content.formats import FormatError
from yomiflow.content.segment.structure import PIPELINE_VERSION
from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.audit import audit_volume_quality
from yomiflow.engines.translate.choices import DISMISSED_EVENT, without_dismissed
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.reading import ReadResult, read_volume
from yomiflow.engines.translate.state import RefineMode
from yomiflow.infra.llm.mock import MockProvider
from yomiflow.infra.llm.runtime import LLMRunner, RetryPolicy
from yomiflow.infra.llm.types import LLMRequest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.usecases.library.export import export_volume
from yomiflow.usecases.library.importing import file_sha256, import_epub
from yomiflow.usecases.library.reimport import _rebuild_turns, reimport_volume

P = [f"Paragraph number {i} walks along the river with a steady pace." for i in range(6)]


def _book(path: Path, paras: list[str], css: str = "p { margin: 0 }") -> Path:
    body1 = "<h1>One</h1>" + "".join(f"<p>{t}</p>" for t in paras[:3])
    body2 = "<h1>Two</h1>" + "".join(f"<p>{t}</p>" for t in paras[3:])
    return build_epub(
        path, [Chapter("c1.xhtml", "One", body1), Chapter("c2.xhtml", "Two", body2)], css=css
    )


def _translate(conn: sqlite3.Connection, s: repo.SegmentRow, text: str) -> None:
    repo.write_machine_translation(
        conn,
        segment_id=s.id,
        text=text,
        origin="llm",
        model="m",
        cache_key=None,
        notes=f"⟦{s.ordinal}#1|ri>to⟧",
    )


def _translate_all(conn: sqlite3.Connection, vol: int) -> None:
    for s in repo.list_segments(conn, volume_id=vol):
        _translate(conn, s, "VI " + s.source_text)


def _texts(conn: sqlite3.Connection, vol: int) -> dict[str, repo.TranslationRow]:
    segs = repo.list_segments(conn, volume_id=vol)
    trs = repo.get_translations(conn, [s.id for s in segs])
    return {s.plain_text: trs[s.id] for s in segs if s.id in trs}


def test_reimport_from_a_sigil_edit_keeps_unchanged_translations_and_locks(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    seg2 = next(s for s in repo.list_segments(conn, volume_id=old) if s.plain_text == P[2])
    repo.set_human_translation(conn, segment_id=seg2.id, text="Đoạn hai, sửa tay.")
    conn.execute(
        "INSERT INTO llm_call (volume_id, purpose, provider, model, cost_usd) "
        "VALUES (?, 't', 'p', 'm', 0.5)",
        (old,),
    )
    # Sigil: a new first paragraph, paragraph 1 reworded, paragraph 4 deleted
    edited = [
        "A brand new opening line nobody translated yet.",
        P[0],
        P[1] + " Fixed.",
        P[2],
        P[3],
        P[5],
    ]
    report = reimport_volume(
        conn, old, _book(tmp_path / "fixed.epub", edited), books_dir=tmp_path / "b"
    )
    new = report.volume_id
    assert new != old
    assert [v.id for v in repo.list_volumes(conn)] == [new]  # the old one is archived, intact
    assert repo.get_volume(conn, old).archived_at is not None
    assert repo.get_volume(conn, new).ordinal == 1
    texts = _texts(conn, new)
    assert texts[P[0]].text == "VI " + P[0]
    assert texts[P[2]].text == "Đoạn hai, sửa tay." and texts[P[2]].human_locked
    assert P[1] + " Fixed." not in texts and edited[0] not in texts
    # notes follow the new segment numbers
    seg0 = next(s for s in repo.list_segments(conn, volume_id=new) if s.plain_text == P[0])
    assert texts[P[0]].notes == f"⟦{seg0.ordinal}#1|ri>to⟧"
    assert (report.kept, report.locked_kept, report.lost) == (6, 1, 2)
    assert report.untranslated == 2  # the new line and the reworded one
    assert repo.volume_cost(conn, new).cost_usd == pytest.approx(0.5)  # budget keeps counting
    assert repo.get_volume(conn, new).pipeline_version == PIPELINE_VERSION
    out = export_volume(conn, new, tmp_path / "vi.epub", run_epubcheck=False)
    assert (out.mismatched, out.applied, out.untranslated) == (0, 6, 2)


def test_translated_scenes_are_not_paid_for_again(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    edited = [*P[:5], P[5] + " More."]  # only chapter two's last paragraph changes
    new = reimport_volume(
        conn, old, _book(tmp_path / "fixed.epub", edited), books_dir=tmp_path / "b"
    ).volume_id
    mock = MockProvider(responder=translator_responder)
    runner = LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None))
    stats = Translator(tmp_path / "s.db", runner=runner, model="m").translate_volume(new)
    assert stats.scenes_reused == 1  # chapter one replayed from the rebuilt turn
    assert all("# One" not in c.messages[1].content for c in mock.calls)  # never sent again
    # Only the changed line of chapter two: its carried-over neighbours are not paid again.
    assert stats.segments_written == 1 and stats.segments_locked == 0


def test_reimport_after_a_span_rule_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Why reimport exists: change a cleanup rule, reimport; unchanged segments keep text and locks.
    import yomiflow.content.epub.css as css_mod

    css = "p { margin: 0 }\n@media screen { .m { font-style: italic } }"
    paras = [*P[:5], f'Here is an <span class="m">important</span> word in {P[5]}']
    original = css_mod._media_applies
    monkeypatch.setattr(css_mod, "_media_applies", lambda _p: False)  # the "old" pipeline
    conn = connect(tmp_path / "s.db")
    src = _book(tmp_path / "a.epub", paras, css)
    old = import_epub(conn, src, books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    segs = repo.list_segments(conn, volume_id=old)
    span_seg = next(s for s in segs if "important" in s.plain_text)
    other = next(s for s in segs if s.plain_text == P[1])
    repo.set_human_translation(conn, segment_id=other.id, text="Tay.")
    monkeypatch.setattr(css_mod, "_media_applies", original)  # the rule changes
    css_mod._matcher.cache_clear()  # as in the new version's own process
    report = reimport_volume(conn, old, None, books_dir=tmp_path / "b")  # from its own source
    texts = _texts(conn, report.volume_id)
    assert texts[P[1]].text == "Tay." and texts[P[1]].human_locked
    assert all(texts[t].text == "VI " + t for t in (P[0], P[2], P[3], P[4]))
    # the span is a placeholder now: the old machine text has no <t1>, so it is dropped
    assert span_seg.plain_text not in texts and report.dropped == 1
    assert report.locked_tag_mismatch == []


def test_reimport_keeps_reading_ahead_and_its_approval(tmp_path: Path) -> None:
    # Release audit: the new volume had no prescan.done, approval or map checkpoints, so the
    # next run read the whole book ahead again (paid) and asked for review again.
    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    one, two = repo.list_chapters(conn, old)[-2:]
    repo.put_prescan(conn, volume_id=old, stage="cast@x", data="{}")
    for ch in (one, two):
        repo.put_prescan(conn, volume_id=old, stage="map@x", chapter_id=ch.id, data=ch.title)
    repo.add_event(conn, volume_id=old, kind="prescan.done", payload={"map_failed": []})
    assert repo.approve_bible(conn, old)
    edited = [*P[:5], P[5] + " More."]  # chapter two changes, chapter one does not
    new = reimport_volume(
        conn, old, _book(tmp_path / "f.epub", edited), books_dir=tmp_path / "b"
    ).volume_id
    assert repo.prescan_done(conn, new, dry_run=False) == {"map_failed": []}
    assert repo.bible_approved(conn, new)
    new_one, new_two = repo.list_chapters(conn, new)[-2:]
    assert repo.get_prescan(conn, volume_id=new, stage="cast@x") == "{}"
    assert repo.get_prescan(conn, volume_id=new, stage="map@x", chapter_id=new_one.id) == "One"
    # The changed chapter's facts no longer match its text: a rerun maps it again.
    assert repo.get_prescan(conn, volume_id=new, stage="map@x", chapter_id=new_two.id) is None


def test_a_hand_edit_on_a_repeated_line_stays_nearest_and_is_listed(tmp_path: Path) -> None:
    # Release audit: repeated paragraphs were matched first come, first served, so deleting the
    # first one handed the hand edit's place to the machine text of the other.
    same = "Yes, she said quietly, and nothing more than that."

    def one_chapter(path: Path, paras: list[str]) -> Path:
        body = "<h1>One</h1>" + "".join(f"<p>{t}</p>" for t in paras)
        return build_epub(path, [Chapter("c1.xhtml", "One", body)])

    conn = connect(tmp_path / "s.db")
    paras = [P[0], same, P[1], P[2], same, P[3]]
    old = import_epub(conn, one_chapter(tmp_path / "a.epub", paras), books_dir=tmp_path / "b")
    _translate_all(conn, old)
    second = [s for s in repo.list_segments(conn, volume_id=old) if s.plain_text == same][1]
    repo.set_human_translation(conn, segment_id=second.id, text="Ừ, cô nói khẽ.")
    edited = [P[0], P[1], P[2], same, P[3], P[4]]  # the first repeat is gone
    report = reimport_volume(
        conn, old, one_chapter(tmp_path / "f.epub", edited), books_dir=tmp_path / "b"
    )
    moved = next(
        s for s in repo.list_segments(conn, volume_id=report.volume_id) if s.plain_text == same
    )
    tr = repo.get_translations(conn, [moved.id])[moved.id]
    assert tr.text == "Ừ, cô nói khẽ." and tr.human_locked
    assert report.locked_lost == [] and report.locked_moved == [moved.id]


def test_a_repeat_found_by_text_stays_in_its_chapter(tmp_path: Path) -> None:
    # Review: the text fallback compared chapter-local positions, so a short repeat could take
    # the hand edit of the same line in another chapter.
    same = "Yes."  # short: no series-wide override fills it in anyway

    def book(path: Path, docs: tuple[str, str], one: list[str], two: list[str]) -> Path:
        return build_epub(
            path,
            [
                Chapter(docs[0], "One", "<h1>One</h1>" + "".join(f"<p>{t}</p>" for t in one)),
                Chapter(docs[1], "Two", "<h1>Two</h1>" + "".join(f"<p>{t}</p>" for t in two)),
            ],
        )

    conn = connect(tmp_path / "s.db")
    old_book = book(
        tmp_path / "a.epub", ("c1.xhtml", "c2.xhtml"), [P[0], P[1], same], [P[2], same, P[3]]
    )
    old = import_epub(conn, old_book, books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    two = repo.list_chapters(conn, old)[-1]
    mine = next(s for s in repo.list_segments(conn, chapter_id=two.id) if s.plain_text == same)
    repo.set_human_translation(conn, segment_id=mine.id, text="Ừ.")
    # Files renamed (no match by document): only the text fallback can pair the lines.
    new_book = book(
        tmp_path / "f.epub", ("d1.xhtml", "d2.xhtml"), [P[0], same, P[1]], [P[2], same, P[3]]
    )
    new = reimport_volume(conn, old, new_book, books_dir=tmp_path / "b").volume_id
    new_two = repo.list_chapters(conn, new)[-1]
    seg = next(s for s in repo.list_segments(conn, chapter_id=new_two.id) if s.plain_text == same)
    tr = repo.get_translations(conn, [seg.id])[seg.id]
    assert tr.text == "Ừ." and tr.human_locked


@pytest.mark.parametrize("renamed", [False, True])
def test_repeated_lines_do_not_swap_translations(tmp_path: Path, renamed: bool) -> None:
    # Matched by the nearest number, a paragraph added above handed the first "No." the
    # translation of the second, and the second what was left.
    def one_chapter(path: Path, doc: str, paras: list[str]) -> Path:
        body = "<h1>One</h1>" + "".join(f"<p>{t}</p>" for t in paras)
        return build_epub(path, [Chapter(doc, "One", body)])

    conn = connect(tmp_path / "s.db")
    paras = [P[0], "No.", P[1], "No.", P[2]]
    old = import_epub(
        conn, one_chapter(tmp_path / "a.epub", "c1.xhtml", paras), books_dir=tmp_path / "b"
    )
    for s in repo.list_segments(conn, volume_id=old):
        repo.write_machine_translation(
            conn, segment_id=s.id, text=f"VI {s.ordinal}", origin="llm", model="m", cache_key=None
        )
    fixed = one_chapter(
        tmp_path / "f.epub", "d1.xhtml" if renamed else "c1.xhtml", [P[4], P[5], *paras]
    )
    new = reimport_volume(conn, old, fixed, books_dir=tmp_path / "b").volume_id
    segs = repo.list_segments(conn, volume_id=new)
    trs = repo.get_translations(conn, [s.id for s in segs])
    assert [trs[s.id].text for s in segs if s.plain_text == "No."] == ["VI 3", "VI 5"]


def test_reworded_hand_edit_is_listed_not_silently_lost(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    seg1 = next(s for s in repo.list_segments(conn, volume_id=old) if s.plain_text == P[1])
    repo.set_human_translation(conn, segment_id=seg1.id, text="Tay.")
    edited = [P[0], P[1] + " Fixed.", *P[2:]]
    report = reimport_volume(
        conn, old, _book(tmp_path / "f.epub", edited), books_dir=tmp_path / "b"
    )
    assert [(x.segment_id, x.text) for x in report.locked_lost] == [(seg1.id, "Tay.")]


def test_locked_text_with_stale_tags_is_kept_and_listed(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    paras = [*P[:5], f"Some <i>slanted</i> words in {P[5]}"]
    old = import_epub(conn, _book(tmp_path / "a.epub", paras), books_dir=tmp_path / "b", series="S")
    seg = next(s for s in repo.list_segments(conn, volume_id=old) if "slanted" in s.plain_text)
    repo.set_human_translation(conn, segment_id=seg.id, text="Vài chữ <t1>nghiêng</t1>.")
    plain = [*P[:5], f"Some slanted words in {P[5]}"]  # Sigil removed the italics
    report = reimport_volume(conn, old, _book(tmp_path / "f.epub", plain), books_dir=tmp_path / "b")
    new_seg = next(
        s for s in repo.list_segments(conn, volume_id=report.volume_id) if "slanted" in s.plain_text
    )
    assert report.locked_tag_mismatch == [new_seg.id]
    assert repo.get_translations(conn, [new_seg.id])[new_seg.id].human_locked


def test_a_book_without_text_does_not_replace_a_volume(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    vol = import_epub(
        conn, _book(tmp_path / "a.epub", ["One.", "Two."]), books_dir=tmp_path / "books"
    )
    _translate_all(conn, vol)
    pictures = build_epub(
        tmp_path / "art.epub", [Chapter("c.xhtml", "", '<p><img src="a.png"/></p>')]
    )
    for force in (False, True):
        with pytest.raises(FormatError, match="không có chữ để dịch"):
            reimport_volume(conn, vol, pictures, books_dir=tmp_path / "books", force=force)
    assert [v.id for v in repo.list_volumes(conn)] == [vol]
    assert "VI Two." in _texts(conn, vol)["Two."].text


def test_a_line_repeated_in_another_book_does_not_make_it_the_same(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    books = tmp_path / "books"
    vol = import_epub(
        conn,
        _book(tmp_path / "a.epub", ["Thanks for reading.", *(f"Old {i}." for i in range(20))]),
        books_dir=books,
    )
    other = _book(
        tmp_path / "b.epub", ["Thanks for reading."] * 60 + [f"New {i}." for i in range(40)]
    )
    with pytest.raises(ValueError, match="sách khác"):
        reimport_volume(conn, vol, other, books_dir=books)
    assert [v.id for v in repo.list_volumes(conn)] == [vol]


def test_archived_volume_refuses_work_and_points_to_its_replacement(tmp_path: Path) -> None:
    from yomiflow.infra.store.errors import StoreError

    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    report = reimport_volume(conn, old, None, books_dir=tmp_path / "b")
    with pytest.raises(StoreError, match=f"tập {report.volume_id}"):
        reimport_volume(conn, old, None, books_dir=tmp_path / "b")
    with pytest.raises(StoreError, match="thay bằng"):
        repo.require_active(conn, old)
    # Every line was carried: the new volume says so instead of copying the old status.
    assert repo.get_volume(conn, report.volume_id).status == "translated"


def test_qa_dismissals_follow_carried_text(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    old = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, old)
    seg = repo.list_segments(conn, volume_id=old)[1]
    repo.write_machine_translation(
        conn,
        segment_id=seg.id,
        text="lặp lặp lặp lặp lặp lặp",
        origin="llm",
        model="m",
        cache_key=None,
    )
    run_qa(conn, old)
    issue = next(i for i in repo.list_qa_issues(conn, volume_id=old) if i.segment_id == seg.id)
    repo.resolve_qa_issue(conn, issue.id)
    new = reimport_volume(conn, old, None, books_dir=tmp_path / "b").volume_id
    run_qa(conn, new)
    assert all(i.code != issue.code for i in repo.list_qa_issues(conn, volume_id=new))


def test_a_cut_short_library_copy_is_copied_again(tmp_path: Path) -> None:
    # A crash or full disk mid-copy left a partial file under the book's final name: importing
    # again must not open (and keep) that file forever.
    src = _book(tmp_path / "b.epub", P)
    books = tmp_path / "books"
    books.mkdir()
    stored = books / f"{file_sha256(src)[:16]}.epub"
    stored.write_bytes(src.read_bytes()[:200])
    conn = connect(tmp_path / "y.db")
    import_epub(conn, src, books_dir=books, series="S")
    assert stored.read_bytes() == src.read_bytes()
    assert [p.name for p in books.iterdir()] == [stored.name]  # no temp file left behind


def _paid(db: Path, vol: int, asks: Callable[[LLMRunner], object]) -> int:
    """How many requests ``asks`` sends."""

    def answer(request: LLMRequest) -> str:
        schema = "\n".join(m.content for m in request.messages)
        if "terminology_score" in schema:
            return json.dumps(dict.fromkeys(SCORES, 90))
        found = re.search(r"\[(\d+)\]\n[^\n]*number 1 ", request.messages[-1].content)
        if '"errors"' in schema:
            wrong = {"kind": "style", "severity": "minor", "quote": "number 1"}
            return json.dumps({"errors": [wrong | {"line": int(found[1])}] if found else []})
        return "OK"

    mock = MockProvider(responder=answer)
    asks(LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None)))
    return len(mock.calls)


SCORES = ("terminology_score", "consistency_score", "style_score")


@pytest.mark.parametrize("edited", [False, True])
def test_paid_reading_is_not_paid_for_again(tmp_path: Path, edited: bool) -> None:
    db = tmp_path / "s.db"
    conn = connect(db)
    vol = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    _rebuild_turns(conn, vol)

    def refine(mode: RefineMode) -> Callable[[LLMRunner], object]:
        return lambda r: Translator(db, runner=r, model="m").refine_volume(vol, mode=mode)

    steps: dict[str, Callable[[LLMRunner], object]] = {
        "session": refine("session"),
        "editor": refine("editor"),
        "score": lambda r: audit_volume_quality(db, r, "m", vol),
        "read": lambda r: read_volume(db, r, "m", vol),
    }
    assert {name: _paid(db, vol, step) for name, step in steps.items()} == dict.fromkeys(steps, 2)
    assert {name: _paid(db, vol, step) for name, step in steps.items()} == dict.fromkeys(steps, 0)
    # Twice: the second one starts from ids that were themselves carried over.
    new = [*P[:3], "Quite another paragraph stands here now.", *P[4:]] if edited else P
    for name in ("b.epub", "c.epub"):
        book = _book(tmp_path / name, new, css=f"p {{ margin: {name[0]} }}")
        vol = reimport_volume(conn, vol, book, books_dir=tmp_path / "b").volume_id
    # Only the second chapter changed. The session pass skips it: it is not all translated now.
    again = 1 if edited else 0
    expected = {"session": 0, "editor": again, "score": again, "read": again}
    assert {name: _paid(db, vol, step) for name, step in steps.items()} == expected
    line = next(s for s in repo.list_segments(conn, volume_id=vol) if s.plain_text == P[1])
    found: list[ReadResult] = []
    _paid(db, vol, lambda r: found.append(read_volume(db, r, "m", vol)))
    assert [(f.segment_id, f.chapter_id) for f in found[0].findings] == [(line.id, line.chapter_id)]


def test_a_scene_not_all_translated_yet_stays_read(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    conn = connect(db)
    vol = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    conn.execute(
        "DELETE FROM translation WHERE segment_id = ?",
        (repo.list_segments(conn, volume_id=vol)[-1].id,),
    )
    conn.commit()

    def edit(runner: LLMRunner) -> object:
        return Translator(db, runner=runner, model="m").refine_volume(vol, mode="editor")

    assert [_paid(db, vol, edit), _paid(db, vol, edit)] == [2, 0]
    vol = reimport_volume(conn, vol, None, books_dir=tmp_path / "b").volume_id
    assert _paid(db, vol, edit) == 0


def test_an_editors_doubt_is_still_listed(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    conn = connect(db)
    vol = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    mock = MockProvider(responder=lambda _r: "? [2] who speaks here?")
    runner = LLMRunner(mock, retry=RetryPolicy(sleep=lambda _: None))
    Translator(db, runner=runner, model="m").refine_volume(vol, mode="editor")

    def doubted() -> list[str]:
        run_qa(conn, vol)
        of = {s.id: s.plain_text for s in repo.list_segments(conn, volume_id=vol)}
        issues = repo.list_qa_issues(conn, volume_id=vol)
        return [of[i.segment_id or 0] for i in issues if i.code == "refine_unresolved"]

    before = doubted()
    assert len(before) == 2  # one in each chapter
    vol = reimport_volume(conn, vol, None, books_dir=tmp_path / "b").volume_id
    assert doubted() == before


@pytest.mark.parametrize("change", ["split", "swapped"])
def test_findings_follow_their_lines_to_other_chapters(tmp_path: Path, change: str) -> None:
    """Two chapters made of one that said everything twice; two chapters that change places."""
    db = tmp_path / "s.db"
    conn = connect(db)
    one, two = (f"<h1>One</h1><p>{P[1]}</p>", f"<h1>Two</h1><p>{P[2]}</p>")

    def book(name: str, *bodies: str) -> Path:
        titled = [Chapter(f"{name}{i}.xhtml", b[4:7], b) for i, b in enumerate(bodies)]
        return build_epub(tmp_path / f"{name}.epub", titled)

    was = book("a", one + one) if change == "split" else book("a", one, two)
    now = book("b", one, one) if change == "split" else book("b", two, one)
    vol = import_epub(conn, was, books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    read: list[ReadResult] = []
    _paid(db, vol, lambda r: read.append(read_volume(db, r, "m", vol)))
    assert read[0].findings
    vol = reimport_volume(conn, vol, now, books_dir=tmp_path / "b").volume_id
    _paid(db, vol, lambda r: read.append(read_volume(db, r, "m", vol)))
    number = {c.id: c.ordinal for c in repo.list_chapters(conn, vol)}
    lines = [s for s in repo.list_segments(conn, volume_id=vol) if s.plain_text == P[1]]
    assert [(f.segment_id, f.chapter_id, f.chapter) for f in read[1].findings] == [
        (s.id, s.chapter_id, number[s.chapter_id]) for s in lines
    ]


@pytest.mark.parametrize("change", ["emphasis", "repeats"])
def test_a_change_the_text_does_not_show_is_read_again(tmp_path: Path, change: str) -> None:
    """Other words in italics; a line said twice whose neighbours went, so either may be meant."""
    db = tmp_path / "s.db"
    conn = connect(db)
    a, b, c = P[1], "Quite another line.", "And a third one."
    was, now = {
        "emphasis": ([f"<em>One</em> {b}", c], ["One <em>Quite</em> another line.", c]),
        "repeats": (["First.", a, b, a, c], ["Other.", a, c, a]),
    }[change]

    def book(name: str, paras: list[str]) -> Path:
        body = "<h1>One</h1>" + "".join(f"<p>{t}</p>" for t in paras)
        return build_epub(tmp_path / name, [Chapter("c1.xhtml", "One", body)])

    vol = import_epub(conn, book("a.epub", was), books_dir=tmp_path / "b", series="S")
    for s in repo.list_segments(conn, volume_id=vol):
        if change == "emphasis" or s.plain_text == a:
            _translate(conn, s, "VI " + s.source_text)

    def edit(runner: LLMRunner) -> object:
        return Translator(db, runner=runner, model="m").refine_volume(vol, mode="editor")

    read: list[ReadResult] = []

    def reread(runner: LLMRunner) -> object:
        read.append(read_volume(db, runner, "m", vol))
        return read

    assert _paid(db, vol, edit if change == "emphasis" else reread) == 1
    vol = reimport_volume(conn, vol, book("b.epub", now), books_dir=tmp_path / "b").volume_id
    if change == "emphasis":
        assert _paid(db, vol, edit) == 1
        return
    _paid(db, vol, reread)
    at = {s.id: s.ordinal for s in repo.list_segments(conn, volume_id=vol)}
    first = min(o for sid, o in at.items() if repo.get_segment(conn, sid).plain_text == a)
    assert [at[f.segment_id] for f in read[1].findings] == [first]


def test_a_dismissed_review_finding_stays_dismissed(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    conn = connect(db)
    vol = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    read: list[ReadResult] = []
    _paid(db, vol, lambda r: read.append(read_volume(db, r, "m", vol)))
    (f,) = read[0].findings
    payload = {"segment_id": f.segment_id, "kind": f.kind, "line_hash": f.line_hash}
    repo.add_event(conn, volume_id=vol, kind=DISMISSED_EVENT, payload=payload | {"dismissed": True})
    vol = reimport_volume(conn, vol, None, books_dir=tmp_path / "b").volume_id
    _paid(db, vol, lambda r: read.append(read_volume(db, r, "m", vol)))
    assert without_dismissed(conn, vol, read[1], 0).dismissed == 1


def test_a_dismissed_finding_about_the_volume_stays_dismissed(tmp_path: Path) -> None:
    conn = connect(tmp_path / "s.db")
    vol = import_epub(conn, _book(tmp_path / "a.epub", P), books_dir=tmp_path / "b", series="S")
    _translate_all(conn, vol)
    term = GlossaryEntry(source="river", target="sông", status="confirmed")
    save_bible(conn, 1, Bible(series="S", glossary=[term]))
    run_qa(conn, vol)
    (drift,) = [i for i in repo.list_qa_issues(conn, volume_id=vol) if i.segment_id is None]
    repo.resolve_qa_issue(conn, drift.id)
    vol = reimport_volume(conn, vol, None, books_dir=tmp_path / "b").volume_id
    run_qa(conn, vol)
    assert not [i for i in repo.list_qa_issues(conn, volume_id=vol) if i.segment_id is None]
