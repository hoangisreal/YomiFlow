"""Rearranging the library (ADR-0028): numbers and series change, the notebooks follow, and what
was paid for survives a move and its undo."""

from __future__ import annotations

import random
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import Chapter, build_epub

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    Anchor,
    Bible,
    Character,
    Edge,
    ScenePov,
    assign_codes,
    remap_volumes,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import code_of
from yomiflow.usecases import planning, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services import Arrangement, Place

LONG = "This sentence is long enough to be remembered for every volume of the series."


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    made = Settings(data_dir=tmp_path / "data").all_on("echo")
    made.ensure_dirs()
    return made


def _book(settings: Settings, tmp_path: Path, series: str, volume: int, text: str = "") -> int:
    body = f"<h1>One</h1><p>{text or f'Line of {series} {volume}.'}</p><p>{LONG}</p>"
    title = f"{series} Vol. {volume}"
    epub = build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "One", body)], title=title)
    return services.import_book(settings, epub, series=series, volume=volume).volume_id


def _shelf(settings: Settings) -> dict[str, list[tuple[int, int]]]:
    out: dict[str, list[tuple[int, int]]] = {}
    for v in services.library(settings):
        out.setdefault(v.series_name, []).append((v.ordinal, v.id))
    return out


def _edge(volume: int, words: tuple[str, str] = ("tớ", "cậu")) -> Edge:
    return Edge(
        src="rin",
        dst="tomo",
        self_term=words[0],
        other_term=words[1],
        anchor=Anchor(volume=volume, chapter=2, segment=5),
        source_volume=volume,
    )


def _notebook(name: str, *volumes: int) -> Bible:
    bible = Bible(
        series=name,
        characters=[
            Character(id="rin", name="Rin", gender="female"),
            Character(id="tomo", name="Tomo", gender="male"),
        ],
        edges=[_edge(v) for v in volumes],
        pov=[ScenePov(volume=v, chapter=1, scene=0, character="rin") for v in volumes],
    )
    assign_codes(bible)  # as saving does
    return bible


def _read_ahead(settings: Settings, vid: int, *, approved: bool = True) -> None:
    with open_db(settings.db_path) as conn:
        repo.add_event(conn, volume_id=vid, kind="prescan.done", payload={"mark": vid})
        if approved:
            repo.add_event(conn, volume_id=vid, kind="bible.approved", payload={})
        repo.set_volume_status(conn, vid, "prescanned")


def _save(settings: Settings, series: str, bible: Bible) -> int:
    with open_db(settings.db_path) as conn:
        sid = repo.get_or_create_series(conn, name=series)
        save_bible(conn, sid, bible)
        return sid


def _load(settings: Settings, sid: int) -> Bible:
    with open_db(settings.db_path) as conn:
        return load_bible(conn, sid)


def _state(settings: Settings, vid: int) -> tuple[bool, bool, str]:
    with open_db(settings.db_path) as conn:
        done, approved = repo.phase1_done(conn, vid), repo.bible_approved(conn, vid)
        return done, approved, repo.get_volume(conn, vid).status


def _move(
    settings: Settings, *places: tuple[int, int | None, int], new: str | None = None
) -> services.Arranged:
    volumes = [Place(volume_id=v, series_id=s, ordinal=n) for v, s, n in places]
    return services.arrange_volumes(settings, Arrangement(volumes=volumes, new_series=new))


def _code(err: pytest.ExceptionInfo[StoreError]) -> str:
    found = code_of(err.value)
    assert found is not None
    return found[0]


# ------------------------------------------------------------------ the notebook
def test_remap_follows_swapped_numbers() -> None:
    bible = _notebook("S", 1, 2)
    bible.proposals = [_edge(2, ("tôi", "anh"))]
    out = remap_volumes(bible, {1: 2, 2: 1})
    assert [(e.anchor.volume if e.anchor else None, e.source_volume) for e in out.edges] == [
        (2, 2),
        (1, 1),
    ]
    assert out.proposals[0].source_volume == 1
    assert [p.volume for p in out.pov] == [2, 1]
    assert bible.edges[0].source_volume == 1  # the original is left alone
    assert remap_volumes(out, {1: 2, 2: 1}) == bible


def test_remap_releases_a_number_that_goes_to_another_volume() -> None:
    out = remap_volumes(_notebook("S", 1, 2), {}, {2})
    # Released terms come first: at the same place, a volume's own terms win.
    assert [e.source_volume for e in out.edges] == [None, 1]
    assert [p.volume for p in out.pov] == [1]
    taken = remap_volumes(_notebook("S", 1, 2), {2: 1}, {1})
    in_force = taken.effective_edge("rin", "tomo", (1, 9, 9))
    assert in_force is not None and in_force.source_volume == 1


# ------------------------------------------------------------------ numbers
def test_numbers_rotate_and_the_notebook_follows(settings: Settings, tmp_path: Path) -> None:
    a, b, c = (_book(settings, tmp_path, "S", n) for n in (1, 2, 3))
    sid = _save(settings, "S", _notebook("S", 1, 2, 3))
    done = _move(settings, (a, sid, 3), (b, sid, 1), (c, sid, 2))
    assert _shelf(settings) == {"S": [(1, b), (2, c), (3, a)]}
    assert [e.source_volume for e in _load(settings, sid).edges] == [3, 1, 2]
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    assert _shelf(settings) == {"S": [(1, a), (2, b), (3, c)]}
    assert _load(settings, sid) == _notebook("S", 1, 2, 3)


def test_retitling_keeps_the_place(settings: Settings, tmp_path: Path) -> None:
    a = _book(settings, tmp_path, "S", 1)
    sid = services.library(settings)[0].series_id
    change = Arrangement(volumes=[Place(volume_id=a, series_id=sid, ordinal=1, title=" Tên mới ")])
    with services.volume_lock(settings, a):  # a run may go on: nothing it reads changes
        done = services.arrange_volumes(settings, change)
    assert services.library(settings)[0].title == "Tên mới"
    assert done.before[0].title == "S Vol. 1"


# ------------------------------------------------------------------ between series
def test_a_move_asks_for_phase_1_again_and_its_undo_does_not(
    settings: Settings, tmp_path: Path
) -> None:
    a, _b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    _book(settings, tmp_path, "T", 1)
    s, t = _save(settings, "S", _notebook("S", 1, 2)), _save(settings, "T", _notebook("T", 1))
    _read_ahead(settings, a)
    done = _move(settings, (a, t, 2))
    assert _state(settings, a) == (False, True, "imported")
    assert _load(settings, s) == _notebook("S", 1, 2)  # nobody took its number
    assert _load(settings, t) == _notebook("T", 1)
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    assert _state(settings, a) == (True, True, "prescanned")
    with open_db(settings.db_path) as conn:
        assert repo.latest_event(conn, volume_id=a, kind="prescan.done") == {"mark": a}


def test_a_number_taken_meanwhile_ends_the_old_entries(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    _book(settings, tmp_path, "T", 1)
    s, t = _save(settings, "S", _notebook("S", 1, 2)), _save(settings, "T", _notebook("T", 1))
    _read_ahead(settings, a)
    _move(settings, (a, t, 2))
    _move(settings, (b, s, 1))  # volume 2 becomes volume 1
    kept = _load(settings, s)
    assert [e.source_volume for e in kept.edges] == [1]  # both start here: the old one goes
    assert [p.volume for p in kept.pov] == [1]
    _move(settings, (a, s, 2))  # back, but its entries are gone: it must be read again
    assert _state(settings, a)[0] is False
    assert _load(settings, s) == kept


def test_a_lone_volume_takes_its_notebook_along(settings: Settings, tmp_path: Path) -> None:
    a = _book(settings, tmp_path, "Alone", 1)
    b = _book(settings, tmp_path, "T", 1)
    s = _save(settings, "Alone", _notebook("Alone", 1))
    _read_ahead(settings, a)
    with open_db(settings.db_path) as conn:
        t = repo.get_or_create_series(conn, name="T")
    done = _move(settings, (a, t, 4))
    assert _state(settings, a) == (True, True, "prescanned")  # nothing to pay again
    moved = _load(settings, t)
    assert (moved.edges[0].source_volume, moved.pov[0].volume) == (4, 4)
    # Undone: the notebook does not stay behind with a book it is not about.
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    assert _load(settings, t).characters == []
    assert _load(settings, s) == _notebook("Alone", 1)
    assert _shelf(settings) == {"Alone": [(1, a)], "T": [(1, b)]}


def test_a_notebook_stays_while_a_volume_it_came_with_does(
    settings: Settings, tmp_path: Path
) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    u = _save(settings, "U", _notebook("U", 1))
    s = _save(settings, "S", _notebook("S", 1, 2))
    for vid in (a, b):
        _read_ahead(settings, vid)
    n = _move(settings, (a, None, 1), (b, None, 2), new="N").series_id
    assert n != s
    _move(settings, (a, u, 2))
    assert _state(settings, b) == (True, True, "prescanned")
    assert _load(settings, n) == _notebook("S", 1, 2)


def test_moving_undoing_and_moving_again_brings_the_notebook_again(
    settings: Settings, tmp_path: Path
) -> None:
    a, b = _book(settings, tmp_path, "Alone", 1), _book(settings, tmp_path, "T", 1)
    _save(settings, "Alone", _notebook("Alone", 1))
    _read_ahead(settings, a)
    with open_db(settings.db_path) as conn:
        t = repo.get_volume(conn, b).series_id
    done = _move(settings, (a, t, 2))
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    _move(settings, (a, t, 2))
    assert _state(settings, a) == (True, True, "prescanned")
    assert [e.source_volume for e in _load(settings, t).edges] == [2]


def test_a_series_with_settings_keeps_them(settings: Settings, tmp_path: Path) -> None:
    a, _b = _book(settings, tmp_path, "Alone", 1), _book(settings, tmp_path, "T", 1)
    _save(settings, "Alone", _notebook("Alone", 1))
    chosen = Bible(series="T", address_style="classic", translator_notes=True)
    t = _save(settings, "T", chosen)
    _read_ahead(settings, a)
    done = _move(settings, (a, t, 2))
    assert _load(settings, t) == chosen
    assert _state(settings, a)[0] is False  # read ahead with this notebook
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    assert _load(settings, t) == chosen


@pytest.mark.parametrize("at_once", [True, False])
def test_undoing_step_by_step_restores_every_entry(
    settings: Settings, tmp_path: Path, at_once: bool
) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    t = _save(settings, "T", _notebook("T", 1))
    s = _save(settings, "S", _notebook("S", 1, 2))
    _read_ahead(settings, a)
    if at_once:
        steps = [_move(settings, (a, t, 1), (b, s, 1))]
    else:
        steps = [_move(settings, (a, t, 1)), _move(settings, (b, s, 1))]
    assert [p.volume for p in _load(settings, s).pov] == [1]
    for step in reversed(steps):
        services.arrange_volumes(settings, Arrangement(volumes=step.before))
    assert _load(settings, s) == _notebook("S", 1, 2)
    assert _state(settings, a) == (True, True, "prescanned")
    assert _shelf(settings) == {"S": [(1, a), (2, b)]}


@pytest.mark.parametrize("undo", [True, False])
def test_a_volume_back_under_another_number_keeps_its_entries(
    settings: Settings, tmp_path: Path, undo: bool
) -> None:
    a, _b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    t, u = _save(settings, "T", _notebook("T", 1)), _save(settings, "U", _notebook("U", 1))
    s = _save(settings, "S", _notebook("S", 1, 2))
    _read_ahead(settings, a)
    steps = [_move(settings, (a, t, 1)), _move(settings, (a, s, 5))]
    assert [p.volume for p in _load(settings, s).pov] == [5, 2]
    if undo:
        for step in reversed(steps):
            services.arrange_volumes(settings, Arrangement(volumes=step.before))
    else:
        _move(settings, (a, u, 1))
        _move(settings, (a, s, 1))
    assert _load(settings, s) == _notebook("S", 1, 2)
    assert _state(settings, a) == (True, True, "prescanned")


def test_volumes_that_return_swapped_keep_their_own_entries(
    settings: Settings, tmp_path: Path
) -> None:
    _a, b, c = (_book(settings, tmp_path, "S", n) for n in (1, 2, 3))
    t = _save(settings, "T", _notebook("T", 1))
    bible = _notebook("S", 1, 2, 3)
    bible.pov[1].character = "tomo"
    s = _save(settings, "S", bible)
    for vid in (b, c):
        _read_ahead(settings, vid)
    _move(settings, (b, t, 1), (c, t, 2))
    _move(settings, (b, s, 3), (c, s, 2))
    assert {p.volume: p.character for p in _load(settings, s).pov} == {
        1: "rin",
        2: "rin",
        3: "tomo",
    }
    assert _state(settings, b)[0] and _state(settings, c)[0]


def test_a_notebook_brought_in_first_waits_for_its_volumes(
    settings: Settings, tmp_path: Path
) -> None:
    a = _book(settings, tmp_path, "T", 1)
    _book(settings, tmp_path, "T", 2)
    services.remove_volume(settings, a)
    services.restore_volume(settings, a)
    s = _save(settings, "S", _notebook("S", 1, 2, 3))
    _move(settings, (a, s, 3))
    assert [p.volume for p in _load(settings, s).pov] == [1, 2, 3]
    _book(settings, tmp_path, "S", 1)  # ``a`` was number 1 once, but in another series
    assert [p.volume for p in _load(settings, s).pov] == [1, 2, 3]


@pytest.mark.parametrize("seed", range(12))
def test_no_volume_ever_gets_the_entries_of_another(
    settings: Settings, tmp_path: Path, seed: int
) -> None:
    """Random moves, undos, removals, restores and runs of Phase 1. A volume marks its entries
    with its id (as the chapter): one that is read ahead has exactly its own."""
    rng = random.Random(seed)
    series = [_save(settings, name, _notebook(name)) for name in ("S", "T", "U")]
    vols = [
        _book(settings, tmp_path, name, n, text=f"{name}{n} words.")
        for name, n in (("S", 1), ("S", 2), ("S", 3), ("T", 1), ("T", 2), ("U", 1))
    ]
    undo: list[list[Place]] = []

    def read(conn: sqlite3.Connection, vid: int) -> None:
        v = repo.get_volume(conn, vid)
        bible = load_bible(conn, v.series_id)
        bible.pov = [p for p in bible.pov if p.volume != v.ordinal]
        bible.edges = [e for e in bible.edges if e.source_volume != v.ordinal]
        bible.pov.append(ScenePov(volume=v.ordinal, chapter=vid, scene=0, character="rin"))
        edge = _edge(v.ordinal)
        edge.evidence = [str(vid)]
        bible.edges.append(edge)
        save_bible(conn, v.series_id, bible)
        repo.add_event(conn, volume_id=vid, kind="prescan.done", payload={})

    log: list[object] = []
    for _ in range(30):
        shelf = {v.id: v for v in services.library(settings)}
        gone = [vid for vid in vols if vid not in shelf]
        op = rng.choice(["move", "move", "move", "undo", "undo", "read", "read", "archive"])
        if op == "undo" and undo:
            change = undo.pop()
        elif op == "read":
            with open_db(settings.db_path) as conn:
                read(conn, vid := rng.choice(list(shelf)))
            log.append(("read", vid))
            continue
        elif op == "archive":
            if gone:
                services.restore_volume(settings, gone[0])
            else:
                services.remove_volume(settings, rng.choice(list(shelf)))
            log.append(("archive", gone))
            continue
        else:
            some = rng.sample(sorted(shelf), rng.randint(1, min(3, len(shelf))))
            to = rng.choice(series)
            stay = {v.ordinal for v in shelf.values() if v.series_id == to and v.id not in some}
            free = [n for n in range(1, 7) if n not in stay]
            numbers = rng.sample(free, len(some)) if len(free) >= len(some) else []
            change = [
                Place(volume_id=v, series_id=to, ordinal=n)
                for v, n in zip(some, numbers, strict=False)
            ]
            if not change:
                continue
        log.append((op, [(p.volume_id, p.series_id, p.ordinal) for p in change]))
        try:
            done = services.arrange_volumes(settings, Arrangement(volumes=change))
        except StoreError as err:  # an undo whose place was taken meanwhile
            assert op == "undo", err
            continue
        if op != "undo":
            undo.append(done.before)
        with open_db(settings.db_path) as conn:
            for v in repo.list_volumes(conn):
                bible = load_bible(conn, v.series_id)
                marks = [p.chapter for p in bible.pov if p.volume == v.ordinal]
                marks += [int(e.evidence[0]) for e in bible.edges if e.source_volume == v.ordinal]
                own = [v.id, v.id] if repo.phase1_done(conn, v.id) else []
                assert marks in (own, [v.id, v.id]), (v.id, log)


def test_undo_does_not_drop_what_was_added_since(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    t = _save(settings, "T", _notebook("T", 1))
    s = _save(settings, "S", _notebook("S", 1, 2))
    done = _move(settings, (a, t, 1), (b, s, 1))
    bible = _load(settings, s)
    bible.style_notes = "Giọng kể gần gũi."
    _save(settings, "S", bible)
    services.arrange_volumes(settings, Arrangement(volumes=done.before))
    kept = _load(settings, s)
    assert kept.style_notes == "Giọng kể gần gũi."
    assert [p.volume for p in kept.pov] == [2]


def test_a_newcomer_pushed_out_again_leaves_nothing_to_the_next(
    settings: Settings, tmp_path: Path
) -> None:
    a = _book(settings, tmp_path, "S", 1)
    x = _book(settings, tmp_path, "T", 1)
    _book(settings, tmp_path, "T", 2)
    s, t = _save(settings, "S", _notebook("S", 1)), _save(settings, "T", _notebook("T", 1, 2))
    _move(settings, (x, s, 1), (a, s, 2))
    bible = _load(settings, s)
    bible.pov.append(ScenePov(volume=1, chapter=1, scene=0, character="tomo"))  # x read ahead
    _save(settings, "S", bible)
    _move(settings, (x, t, 1), (a, s, 1))
    assert [(p.volume, p.character) for p in _load(settings, s).pov] == [(1, "rin")]


# ------------------------------------------------------------------ import, remove, restore
def test_an_import_under_a_vacated_number_starts_clean(settings: Settings, tmp_path: Path) -> None:
    a, _b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    t = _save(settings, "T", _notebook("T", 1))
    s = _save(settings, "S", _notebook("S", 1, 2, 3))
    _read_ahead(settings, a)
    _move(settings, (a, t, 1))
    new = _book(settings, tmp_path, "S", 1, text="Another first volume.")
    assert [p.volume for p in _load(settings, s).pov] == [2, 3]
    # The number went through other hands, so its first holder is read ahead again.
    services.remove_volume(settings, new)
    _move(settings, (a, s, 1))
    assert _state(settings, a)[0] is False
    # Nobody ever had number 3: its entries were there before the book on purpose.
    _book(settings, tmp_path, "S", 3)
    assert [p.volume for p in _load(settings, s).pov] == [2, 3]


def test_a_restored_volume_whose_number_went_is_read_ahead_again(
    settings: Settings, tmp_path: Path
) -> None:
    a, b, c = (_book(settings, tmp_path, "S", n) for n in (1, 2, 3))
    s = _save(settings, "S", _notebook("S", 1, 2, 3))
    _read_ahead(settings, a)
    services.remove_volume(settings, a)
    assert services.restore_volume(settings, a).ordinal == 1
    assert _state(settings, a) == (True, True, "prescanned")  # nobody took it: as it was
    services.remove_volume(settings, a)
    _move(settings, (b, s, 1), (c, s, 2))
    assert services.restore_volume(settings, a).ordinal == 3
    assert _state(settings, a) == (False, True, "imported")
    assert [p.volume for p in _load(settings, s).pov] == [1, 2]


def test_a_translated_volume_stays_done_and_keeps_hand_edits(
    settings: Settings, tmp_path: Path
) -> None:
    a = _book(settings, tmp_path, "S", 1)
    _book(settings, tmp_path, "S", 2)
    b = _book(settings, tmp_path, "T", 1)
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, volume_id=a)
        for seg in segs:
            repo.write_machine_translation(
                conn, segment_id=seg.id, text="Dịch.", origin="llm", model="m", cache_key=None
            )
        repo.set_human_translation(conn, segment_id=segs[-1].id, text="Câu của tôi.")
        repo.set_volume_status(conn, a, "translated")
        t = repo.get_volume(conn, b).series_id
        # What the other series remembers for the same sentence is not replaced.
        other = repo.list_segments(conn, volume_id=b)[-1]
        assert other.source_hash == segs[-1].source_hash
        repo.set_human_translation(conn, segment_id=other.id, text="Câu của bộ kia.")
    _move(settings, (a, t, 2))
    card = next(v for v in services.library(settings) if v.id == a)
    assert (card.status, card.translated) == ("translated", card.segments)
    with open_db(settings.db_path) as conn:
        text = repo.get_translations(conn, [segs[-1].id])[segs[-1].id]
        assert (text.text, text.human_locked) == ("Câu của tôi.", True)
        kept = conn.execute(
            "SELECT text FROM human_override WHERE series_id = ? AND source_hash = ?",
            (t, segs[-1].source_hash),
        ).fetchall()
    assert [r["text"] for r in kept] == ["Câu của bộ kia."]


def test_a_line_unlocked_away_stays_unlocked_back_home(settings: Settings, tmp_path: Path) -> None:
    """The series the volume had left still knew the edit, and the next reimport put it back."""
    vid = _book(settings, tmp_path, "A", 1)
    with open_db(settings.db_path) as conn:
        segs = repo.list_segments(conn, volume_id=vid)
    line = next(s for s in segs if s.plain_text == LONG)  # only long ones are remembered
    services.edit_segment(settings, line.id, "Bản cũ của người đọc.")
    moved = services.arrange_volumes(
        settings, Arrangement(volumes=[Place(volume_id=vid, ordinal=1)], new_series="B")
    )
    services.unlock_segment(settings, line.id)
    services.arrange_volumes(settings, Arrangement(volumes=moved.before))
    new = services.reimport(settings, vid, force=True).volume_id
    with open_db(settings.db_path) as conn:
        ids = [s.id for s in repo.list_segments(conn, volume_id=new)]
        rows = repo.get_translations(conn, ids)
    assert rows and not any(t.human_locked for t in rows.values())


def test_unlocking_a_line_away_leaves_an_edit_the_old_series_still_uses(
    settings: Settings, tmp_path: Path
) -> None:
    """The volume that left had the line from another one, which stayed and keeps it."""

    def line(vid: int) -> int:
        with open_db(settings.db_path) as conn:
            segs = repo.list_segments(conn, volume_id=vid)
        return next(s.id for s in segs if s.plain_text == LONG)

    first = _book(settings, tmp_path, "A", 1)
    services.edit_segment(settings, line(first), "Câu của người đọc.")
    moved = _book(settings, tmp_path, "A", 2)
    away = Arrangement(volumes=[Place(volume_id=moved, ordinal=1)], new_series="B")
    services.arrange_volumes(settings, away)
    services.unlock_segment(settings, line(moved))
    later = _book(settings, tmp_path, "A", 3)
    with open_db(settings.db_path) as conn:
        now = repo.get_translations(conn, [line(first), line(later)])
        away_now = repo.get_translations(conn, [line(moved)])[line(moved)]
    assert [(t.text, t.human_locked) for t in now.values()] == [("Câu của người đọc.", True)] * 2
    assert not away_now.human_locked


def test_unlocking_a_line_away_leaves_the_edits_of_the_old_series(
    settings: Settings, tmp_path: Path
) -> None:
    moved, stays = (_book(settings, tmp_path, "A", n) for n in (1, 2))
    lines = []
    for vid in (moved, stays):
        with open_db(settings.db_path) as conn:
            segs = repo.list_segments(conn, volume_id=vid)
        lines.append(next(s.id for s in segs if s.plain_text == LONG))
    services.edit_segment(settings, lines[0], "Câu của tập một.")
    away = Arrangement(volumes=[Place(volume_id=moved, ordinal=1)], new_series="B")
    services.arrange_volumes(settings, away)
    services.edit_segment(settings, lines[1], "Câu của tập hai.")
    services.unlock_segment(settings, lines[0])
    later = _book(settings, tmp_path, "A", 3)
    with open_db(settings.db_path) as conn:
        ids = [s.id for s in repo.list_segments(conn, volume_id=later)]
        rows = repo.get_translations(conn, ids)
    assert [t.text for t in rows.values()] == ["Câu của tập hai."]


def test_two_lone_books_become_a_series(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "A", 1), _book(settings, tmp_path, "B", 1)
    _move(settings, (a, None, 1), (b, None, 2), new="Bộ mới")
    assert _shelf(settings) == {"Bộ mới": [(1, a), (2, b)]}


def test_refusals_change_nothing(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    c = _book(settings, tmp_path, "T", 1, text="Line of S 1.")  # the words of volume 1 …
    before = _shelf(settings)
    with open_db(settings.db_path) as conn:
        s, t = (repo.get_volume(conn, v).series_id for v in (a, c))
        # … and, as far as the library can tell, the same file.
        conn.execute("UPDATE volume SET source_sha256 = 'same' WHERE id IN (?, ?)", (a, c))
    with pytest.raises(StoreError) as err:
        _move(settings, (a, s, 2))
    assert _code(err) == "volume_taken"
    with pytest.raises(StoreError) as err:
        _move(settings, (a, t, 5))
    assert _code(err) == "already_imported"
    with pytest.raises(NotFoundError):
        _move(settings, (a, 999, 1))
    with pytest.raises(NotFoundError):
        _move(settings, (999, s, 1))
    with services.volume_lock(settings, b), pytest.raises(StoreError) as err:
        _move(settings, (a, s, 9))
    assert _code(err) == "volume_busy"
    services.remove_volume(settings, b)
    with pytest.raises(StoreError) as err:
        _move(settings, (b, s, 9))
    assert _code(err) == "volume_removed"
    assert {name: vols for name, vols in _shelf(settings).items() if name == "T"} == {
        "T": before["T"]
    }
    with pytest.raises(ValueError):
        Arrangement(volumes=[Place(volume_id=a, ordinal=1)])  # neither a series nor a name


# ------------------------------------------------------------------ exports
def test_an_export_is_never_another_volumes_book(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "S", 1), _book(settings, tmp_path, "S", 2)
    sid = services.library(settings)[0].series_id
    services.export(settings, a)
    assert services.last_export(settings, a)[0].downloadable
    _move(settings, (a, sid, 2), (b, sid, 1))
    assert services.last_export(settings, a)[0].downloadable  # the file is still its own …
    services.export(settings, b)  # … until volume 1 is written again, now another book
    assert services.last_export(settings, b)[0].downloadable
    assert not services.last_export(settings, a)[0].downloadable


# ------------------------------------------------------------------ whole series
def test_rename_and_the_name_of_an_emptied_series(settings: Settings, tmp_path: Path) -> None:
    a, b = _book(settings, tmp_path, "Old", 1), _book(settings, tmp_path, "Other", 1)
    with open_db(settings.db_path) as conn:
        old, other = (repo.get_volume(conn, v).series_id for v in (a, b))
    assert services.rename_series(settings, old, "  OLD   name ").name == "OLD name"
    with pytest.raises(StoreError) as err:
        services.rename_series(settings, old, "other")
    assert _code(err) == "series_name_taken"
    with pytest.raises(StoreError) as err:
        services.rename_series(settings, old, "  ")
    assert _code(err) == "series_name_empty"
    with pytest.raises(NotFoundError):
        services.rename_series(settings, 999, "x")
    _move(settings, (b, old, 2))
    assert services.rename_series(settings, old, "Other").name == "Other"
    assert _shelf(settings) == {"Other": [(1, a), (2, b)]}
    with open_db(settings.db_path) as conn:
        assert repo.get_series(conn, other).name == f"Other (cũ {other})"


def test_merge_keeps_free_numbers(settings: Settings, tmp_path: Path) -> None:
    ids = [_book(settings, tmp_path, "S", n) for n in (1, 2, 5)]
    more = [_book(settings, tmp_path, "S!", n) for n in (2, 3)]
    with open_db(settings.db_path) as conn:
        s, s2 = (repo.get_volume(conn, v).series_id for v in (ids[0], more[0]))
    services.arrange_volumes(settings, services.merge_plan(settings, s2, s))
    assert _shelf(settings) == {
        "S": [(1, ids[0]), (2, ids[1]), (3, more[1]), (5, ids[2]), (6, more[0])]
    }
    with pytest.raises(StoreError) as err:
        services.merge_plan(settings, s2, s)
    assert _code(err) == "series_empty"
    with pytest.raises(StoreError) as err:
        services.merge_plan(settings, s, s)
    assert _code(err) == "series_merge_self"


def test_series_keep_the_order_they_were_given(settings: Settings, tmp_path: Path) -> None:
    for name in ("A", "B", "C"):
        _book(settings, tmp_path, name, 1)
    ids = {v.series_name: v.series_id for v in services.library(settings)}
    services.order_series(settings, [ids["C"], ids["A"]])
    assert {v.series_name: v.series_position for v in services.library(settings)} == {
        "A": 2,
        "B": None,
        "C": 1,
    }
    with pytest.raises(NotFoundError):
        services.order_series(settings, [ids["B"], 999])
    assert services.library(settings)[2].series_position == 1  # refused as a whole


def test_a_moved_volume_is_planned_with_phase_1(settings: Settings, tmp_path: Path) -> None:
    a = _book(settings, tmp_path, "S", 1)
    _book(settings, tmp_path, "S", 2)
    t = _save(settings, "T", _notebook("T", 1))
    _read_ahead(settings, a)
    assert "prescan_map" not in planning.paid_stages(settings, a)
    _move(settings, (a, t, 1))
    assert "prescan_map" in planning.paid_stages(settings, a)


def test_two_words_that_come_to_start_at_one_place_become_one_entry() -> None:
    """Both had one key: neither could be edited, and deleting one took the other along."""
    gone, stays = (
        Edge(
            src="rin",
            dst="tom",
            self_term=word,
            other_term="cậu",
            anchor=Anchor(volume=n, chapter=1, segment=1),
            source_volume=n,
            status="pinned",
        )
        for n, word in ((2, "tớ"), (3, "tôi"))
    )
    out = remap_volumes(Bible(series="S", edges=[stays, gone]), {3: 2}, {2})
    assert [(e.self_term, e.source_volume) for e in out.edges] == [("tôi", 2)]


def _stage(volume: int, words: str, **more: Any) -> Edge:
    said: dict[str, Any] = {
        "status": "pinned",
        "terms_from": "user",
        "source_volume": volume,
    } | more
    anchor = Anchor(volume=volume, chapter=1, segment=1)
    me, you = words.split("/")
    return Edge(src="rin", dst="tom", self_term=me, other_term=you, anchor=anchor, **said)


@pytest.mark.parametrize("swapped", [False, True])
def test_what_a_reader_settled_is_not_lost_when_two_places_become_one(swapped: bool) -> None:
    """A guess gives way to it whatever comes last in the list; two decisions are both kept, one
    in force and one to look at."""

    def after(mine: Edge, there: Edge) -> tuple[list[str], list[str]]:
        edges = [there, mine] if swapped else [mine, there]
        out = remap_volumes(Bible(series="S", edges=edges), {2: 3})
        return [e.self_term for e in out.edges], [e.self_term for e in out.proposals]

    guess = _stage(3, "tôi/cậu", status="proposed", terms_from="llm")
    assert after(_stage(2, "tớ/cậu"), guess) == (["tớ"], [])
    # The words of the volume that moved: those of the place it moves to were for another one.
    assert after(_stage(2, "tớ/cậu"), _stage(3, "em/anh")) == (["tớ"], ["em"])
    assert after(_stage(2, "tớ/cậu"), _stage(3, "tớ/cậu")) == (["tớ"], [])


def test_people_whose_ids_read_alike_keep_their_own_pairs() -> None:
    edges = [
        Edge(src=src, dst=dst, self_term="tớ", other_term="cậu", source_volume=1)
        for src, dst in (("a>b", "c"), ("a", "b>c"))
    ]
    assert len(remap_volumes(Bible(series="S", edges=edges), {1: 2}).edges) == 2
