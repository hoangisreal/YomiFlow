"""A pair the translation words its own way, on purpose and throughout: offered for the notebook."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import Bible, Character, Edge, Status
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import connect
from yomiflow.interfaces import cli
from yomiflow.interfaces.web.app import create_app
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import import_epub
from yomiflow.usecases.services import BibleConflictError

LINES = 30
NATURAL = "“Tôi đã nói với cậu rồi mà.”"
TABLE = "“Tao đã nói với mày rồi mà.”"


def _volume(
    tmp_path: Path,
    *,
    volume: int = 1,
    status: Status = "confirmed",
    terms_from: str = "llm",
    words: tuple[str, str] = ("tao", "mày"),
    quotes: int = 1,
) -> tuple[Settings, int]:
    settings = Settings(data_dir=tmp_path / "d").all_on("echo")
    settings.ensure_dirs()
    conn = connect(settings.db_path)
    said = " She sighed. ".join(["“I told you so, number {n}.”"] * quotes)
    body = "".join(f"<p>{said.format(n=n)}</p>" for n in range(LINES))
    epub = build_epub(
        tmp_path / f"b{volume}.epub", [Chapter("c.xhtml", "C", body)], title=f"B{volume}"
    )
    vid = import_epub(conn, epub, books_dir=settings.books_dir, series="S", volume=volume)
    if volume == 1:
        bible = Bible(
            series="S",
            characters=[
                Character(id="mei", name="Mei", gender="female"),
                Character(id="kai", name="Kai", gender="male"),
            ],
            edges=[
                Edge(
                    src="mei",
                    dst="kai",
                    self_term=words[0],
                    other_term=words[1],
                    status=status,
                    terms_from=terms_from,
                    source_volume=1,
                )
            ],
        )
        save_bible(conn, repo.get_volume(conn, vid).series_id, bible)
    return settings, vid


def _say(settings: Settings, vid: int, *lines: tuple[str, str]) -> None:
    """Translate the volume's first spoken lines: ``(text, words marked as on purpose)``."""
    conn = connect(settings.db_path)
    bible = load_bible(conn, repo.get_volume(conn, vid).series_id)
    mei, kai = (bible.character(c) for c in ("mei", "kai"))
    assert mei is not None and kai is not None
    spoken = [s for s in repo.list_segments(conn, volume_id=vid) if "“" in s.plain_text]
    for seg, (text, meant) in zip(spoken, lines, strict=False):
        mark = f"|p={meant}" if meant else ""
        repo.write_machine_translation(
            conn,
            segment_id=seg.id,
            text=text,
            origin="llm",
            model="m",
            cache_key=None,
            notes=f"⟦{seg.ordinal}#1|{mei.code}>{kai.code}{mark}⟧",
        )
    conn.commit()


def _row(settings: Settings, vid: int) -> services.AddressRow:
    return services.address_review(settings, vid).rows[0]


def test_words_used_on_purpose_throughout_are_offered(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 5, (NATURAL, ""), (TABLE, ""))
    row = _row(settings, vid)
    assert row.suggestion == services.AddressSuggestion(
        self_term="tôi", other_term="cậu", lines=6, total=7
    )
    assert row.needs_review
    # Said once in the inbox, naming both pairs; a run does not stop for it (nothing is broken).
    found = [i.message for i in services.qa(settings, vid) if i.code == "bible_suspect"]
    assert len(found) == 1 and "tôi/cậu" in found[0] and "tao/mày" in found[0]
    assert services.flagged_pairs(settings, vid) == 0


def test_the_text_picks_the_pair_not_the_number_of_marks(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(
        settings,
        vid,
        *[(NATURAL, "tôi/cậu")] * 4,
        *[(NATURAL, "")] * 20,
        *[("“Em nói với anh rồi mà.”", "em/anh")] * 5,  # marked more often, said less
    )
    assert _row(settings, vid).suggestion == services.AddressSuggestion(
        self_term="tôi", other_term="cậu", lines=24, total=29
    )


@pytest.mark.parametrize(
    "lines",
    [
        [(NATURAL, "tôi/cậu")] * 3,  # a scene's worth of nothing
        [(NATURAL, "tôi/cậu")] * 5 + [(TABLE, "")] * 3,  # one mood of a pair that says tao/mày
        [(NATURAL, "tôi/cậu")] * 3 + [("“Em nói với anh rồi mà.”", "em/anh")] * 3,  # no agreement
        [("“Nói rồi mà.”", "tôi/cậu")] * 6,  # marked, but no word of address in the text
        [(TABLE, "tôi/cậu")] * 6,  # marked, but the text follows the notebook
        [(NATURAL, "vai công chúa")] * 6,  # not a pair of address words
    ],
)
def test_too_few_or_mixed_lines_offer_nothing(tmp_path: Path, lines: list[tuple[str, str]]) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *lines)
    assert _row(settings, vid).suggestion is None


@pytest.mark.parametrize(("status", "terms_from"), [("pinned", "llm"), ("confirmed", "user")])
def test_the_users_own_pair_is_not_second_guessed(
    tmp_path: Path, status: Status, terms_from: str
) -> None:
    settings, vid = _volume(tmp_path, status=status, terms_from=terms_from)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    assert _row(settings, vid).suggestion is None
    assert not any(i.code == "bible_suspect" for i in services.qa(settings, vid))


def test_a_paragraph_that_uses_both_pairs_does_not_speak_for_the_new_one(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path, quotes=2)
    _say(settings, vid, *[(f"{NATURAL} Cô thở dài. {TABLE}", "tôi/cậu")] * 6)
    with connect(settings.db_path) as conn:
        for seg_id, notes in conn.execute("SELECT segment_id, notes FROM translation").fetchall():
            second = notes.replace("#1|", "#2|").replace("|p=tôi/cậu", "")
            conn.execute(
                "UPDATE translation SET notes = ? WHERE segment_id = ?", (notes + second, seg_id)
            )
    assert _row(settings, vid).suggestion is None


def test_a_hand_edited_line_is_not_counted(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 4)
    conn = connect(settings.db_path)
    first = next(s for s in repo.list_segments(conn, volume_id=vid) if "“" in s.plain_text)
    services.edit_segment(settings, first.id, "“Tôi bảo cậu rồi.”")
    assert _row(settings, vid).suggestion is None


def test_taking_the_offer_changes_the_pair_and_nothing_else(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 8, (TABLE, ""))
    review = services.address_review(settings, vid)
    key = review.rows[0].key
    saved = services.set_edge_words(settings, vid, key, "tôi", "cậu", revision=review.revision)
    row = saved.row
    assert (row.self_term, row.other_term, row.status) == ("tôi", "cậu", "pinned")
    assert row.terms_from == "user" and row.suggestion is None and not row.needs_review
    # The lines already speak so: no offer to pay for translating their scenes again.
    assert saved.changed_characters == []
    assert services.bible_view(settings, vid).pending_characters == []
    # The findings are fresh: the notes about the old pair are gone, the odd line is named.
    with connect(settings.db_path) as conn:
        codes = [i.code for i in repo.list_qa_issues(conn, volume_id=vid)]
    assert "deviation" not in codes and "bible_suspect" not in codes
    assert codes.count("pronoun") == 1
    with pytest.raises(BibleConflictError):
        services.set_edge_words(settings, vid, key, "tôi", "cậu", revision=review.revision)


def test_keeping_the_notebooks_pair_settles_the_offer(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    review = services.address_review(settings, vid)
    saved = services.set_edge_words(
        settings, vid, review.rows[0].key, "tao", "mày", revision=review.revision
    )
    assert saved.row.suggestion is None and saved.row.status == "pinned"
    assert (saved.row.self_term, saved.row.other_term) == ("tao", "mày")


@pytest.mark.parametrize("words", [("tao", "Kai-kun"), ("Tao", "mày")])
def test_any_pair_the_notebook_has_can_be_kept(tmp_path: Path, words: tuple[str, str]) -> None:
    """An imported notebook may hold a name or a capital: keeping it is no new pair to check."""
    settings, _ = _volume(tmp_path, words=words)
    settings, vid = _volume(tmp_path, volume=2)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    review = services.address_review(settings, vid)
    assert review.rows[0].suggestion is not None
    saved = services.set_edge_words(
        settings, vid, review.rows[0].key, *words, revision=review.revision
    )
    assert (saved.row.self_term, saved.row.other_term) == words
    assert saved.row.status == "pinned" and saved.row.suggestion is None
    assert saved.changed_characters == []
    assert len(services.address_review(settings, vid).rows) == 1


@pytest.mark.parametrize(("kind", "pending"), [("translate", ["kai", "mei"]), ("prescan", [])])
def test_a_job_that_still_writes_the_old_pair_keeps_the_retranslation_offer(
    tmp_path: Path, kind: str, pending: list[str]
) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    with connect(settings.db_path) as conn:
        repo.start_job(conn, volume_id=vid, kind=kind)
        conn.execute("UPDATE job SET status = 'running'")
    review = services.address_review(settings, vid)
    services.set_edge_words(
        settings, vid, review.rows[0].key, "tôi", "cậu", revision=review.revision
    )
    assert services.bible_view(settings, vid).pending_characters == pending


def test_other_words_offer_to_translate_the_scenes_again(tmp_path: Path) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    review = services.address_review(settings, vid)
    saved = services.set_edge_words(
        settings, vid, review.rows[0].key, "em", "anh", revision=review.revision
    )
    assert saved.changed_characters == ["kai", "mei"]


def test_a_pair_from_an_earlier_volume_changes_from_this_volume_on(tmp_path: Path) -> None:
    settings, first = _volume(tmp_path)
    _say(settings, first, *[(TABLE, "")] * 6)
    settings, second = _volume(tmp_path, volume=2)
    _say(settings, second, *[(NATURAL, "tôi/cậu")] * 6)
    review = services.address_review(settings, second)
    assert _row(settings, first).suggestion is None  # that volume says tao/mày
    row = next(r for r in review.rows if r.suggestion)
    saved = services.set_edge_words(
        settings, second, row.key, "tôi", "cậu", revision=review.revision
    )
    assert (saved.row.volume, saved.row.chapter) == (2, 1)
    bible = services.bible_view(settings, second).bible
    words = {
        v: (e.self_term, e.other_term)
        for v in (1, 2, 3)
        if (e := bible.effective_edge("mei", "kai", (v, 1, 1))) is not None
    }
    assert words == {1: ("tao", "mày"), 2: ("tôi", "cậu"), 3: ("tôi", "cậu")}
    assert all(r.suggestion is None for r in services.address_review(settings, second).rows)
    assert not any(i.code == "pronoun" for i in services.qa(settings, first))


def test_api_and_cli_show_and_take_the_offer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings, vid = _volume(tmp_path)
    _say(settings, vid, *[(NATURAL, "tôi/cậu")] * 6)
    assert cli.main(["--data-dir", str(settings.data_dir), "bible", str(vid), "--review"]) == 0
    assert "tôi/cậu" in capsys.readouterr().out
    client = TestClient(base_url="http://localhost", app=create_app(settings))
    url = f"/api/v1/volumes/{vid}/bible/address"
    body = client.get(url).json()
    offer = body["rows"][0]["suggestion"]
    put = {
        "key": body["rows"][0]["key"],
        "self_term": offer["self_term"],
        "other_term": offer["other_term"],
        "revision": body["revision"],
    }
    bad = client.put(f"{url}/words", json={**put, "other_term": "Kai-kun"})
    assert bad.status_code == 422 and bad.json()["code"] == "address_words_invalid"
    assert client.put("/api/v1/volumes/999/bible/address/words", json=put).status_code == 404
    gone = client.put(f"{url}/words", json={**put, "key": "x>y@0.0.0"})
    assert gone.status_code == 422 and gone.json()["code"] == "edge_missing"
    saved = client.put(f"{url}/words", json=put)
    assert saved.status_code == 200 and saved.json()["row"]["other_term"] == "cậu"
    assert client.put(f"{url}/words", json=put).status_code == 409
