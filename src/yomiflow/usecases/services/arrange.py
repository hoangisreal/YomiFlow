"""Rearranging the library: move, renumber and retitle volumes; rename, merge and order series.

A volume number is more than a label: the notebook anchors address terms and narrators to it, so
every change here keeps the notebooks in step (ADR-0028). No model is called.
"""

from __future__ import annotations

import contextlib
import sqlite3
import unicodedata
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field, model_validator

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import Bible, remap_volumes
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import AlreadyImportedError, StoreError, VolumeTakenError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import MAX_VOLUME
from yomiflow.usecases.library.numbers import forget_phase1
from yomiflow.usecases.services.locks import volume_lock

# A volume whose notebook went along to a series without one; ``digest`` tells whether that copy
# was edited since.
CARRIED = "series.notebook_carried"


class Place(BaseModel):
    """Where a volume belongs. ``series_id`` None: the series named by ``new_series``."""

    volume_id: int
    series_id: int | None = None
    ordinal: int = Field(ge=1, le=MAX_VOLUME)
    title: str | None = Field(default=None, max_length=500)  # None or blank: unchanged


class Arrangement(BaseModel):
    volumes: list[Place] = Field(min_length=1, max_length=1000)
    new_series: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _complete(self) -> Arrangement:
        if len({p.volume_id for p in self.volumes}) != len(self.volumes):
            raise ValueError("a volume is listed twice")
        named = bool(self.new_series and self.new_series.strip())
        if not named and any(p.series_id is None for p in self.volumes):
            raise ValueError("new_series is needed for a volume without series_id")
        return self


class Arranged(BaseModel):
    before: list[Place]  # sending this back undoes the change
    series_id: int  # where the first volume listed is now


def affected_volumes(settings: Settings, change: Arrangement) -> list[int]:
    """Every active volume of the series this change touches: their notebooks may change, so
    none of them may be at work. Empty when only titles change."""
    with open_db(settings.db_path) as conn:
        now = {p.volume_id: repo.get_volume(conn, p.volume_id) for p in change.volumes}
        if all(
            (p.series_id, p.ordinal) == (now[p.volume_id].series_id, now[p.volume_id].ordinal)
            for p in change.volumes
        ):
            return []
        series = {v.series_id for v in now.values()}
        series |= {p.series_id for p in change.volumes if p.series_id is not None}
        if change.new_series and (named := repo.find_series(conn, change.new_series.strip())):
            series.add(named.id)
        return [v.id for sid in sorted(series) for v in repo.list_volumes(conn, series_id=sid)]


def arrange_volumes(settings: Settings, change: Arrangement) -> Arranged:
    """Put volumes in other series or under other numbers, all of them or none.

    Translations and hand edits stay with the volume; from now on it is translated with the
    notebook of the series it is in.
    """
    with contextlib.ExitStack() as held:
        for vid in affected_volumes(settings, change):
            held.enter_context(volume_lock(settings, vid))
        with open_db(settings.db_path) as conn, transaction(conn):
            return _arrange(conn, change)


def _arrange(conn: sqlite3.Connection, change: Arrangement) -> Arranged:
    old: dict[int, repo.VolumeRow] = {}
    for p in change.volumes:
        repo.require_active(conn, p.volume_id)
        old[p.volume_id] = repo.get_volume(conn, p.volume_id)
    created: int | None = None
    if any(p.series_id is None for p in change.volumes):
        assert change.new_series is not None
        created = repo.get_or_create_series(conn, name=change.new_series.strip())
    target: dict[int, int] = {}
    for p in change.volumes:
        sid = p.series_id if p.series_id is not None else created
        assert sid is not None
        target[p.volume_id] = repo.get_series(conn, sid).id
    places = {p.volume_id: (target[p.volume_id], p.ordinal) for p in change.volumes}
    touched = sorted({v.series_id for v in old.values()} | set(target.values()))
    before = {sid: repo.list_volumes(conn, series_id=sid) for sid in touched}
    _check_places(conn, before, places)

    moved = {vid for vid, v in old.items() if v.series_id != target[vid]}
    came_back = _returns(conn, before, places, moved)
    undone = {sid: e for sid in touched if (e := _undone(conn, sid, before, places))}
    for sid, change_event in undone.items():
        for left in _departures_of(conn, change_event):
            if left.volume_id in moved and target[left.volume_id] == sid:
                came_back[left.volume_id] = left
    _leave(conn, before, old, moved, keep=undone)
    carried = _carry_notebooks(conn, before, old, places, moved - set(came_back), keep=undone)
    for sid in touched:
        if sid in undone:
            _restore_notebook(conn, sid, undone[sid])
        elif sid not in carried:
            _renumber_notebook(conn, sid, before, places, came_back)
    for vid in sorted(moved):
        repo.copy_overrides(conn, volume_id=vid, to_series=target[vid])
    repo.place_volumes(
        conn,
        [
            (p.volume_id, *places[p.volume_id], (p.title or "").strip() or old[p.volume_id].title)
            for p in change.volumes
        ],
    )
    for vid in sorted(moved):
        if vid in came_back:
            _resume_phase1(conn, vid, _state_left(conn, came_back[vid]))
        elif target[vid] not in carried:
            forget_phase1(conn, vid)
    return Arranged(
        before=[
            Place(volume_id=v.id, series_id=v.series_id, ordinal=v.ordinal, title=v.title)
            for v in old.values()
        ],
        series_id=target[change.volumes[0].volume_id],
    )


def _check_places(
    conn: sqlite3.Connection,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    places: Mapping[int, tuple[int, int]],
) -> None:
    """Refuse two volumes under one number, or the same book twice in one series."""
    final: dict[int, list[tuple[int, repo.VolumeRow]]] = {sid: [] for sid in before}
    for vols in before.values():
        for v in vols:
            sid, ordinal = places.get(v.id, (v.series_id, v.ordinal))
            final[sid].append((ordinal, v))
    for sid, there in final.items():
        name = repo.get_series(conn, sid).name
        numbers: set[int] = set()
        books: dict[str, repo.VolumeRow] = {}
        for ordinal, v in there:
            if ordinal in numbers:
                raise coded(
                    VolumeTakenError(f"bộ {name!r} đã có tập {ordinal}; chọn số tập khác"),
                    "volume_taken",
                    volume=ordinal,
                    series=name,
                )
            numbers.add(ordinal)
            twin = books.setdefault(v.source_sha256, v)
            # Two copies imported on purpose (--force) may stay together, not be brought together.
            if twin is not v and twin.series_id != v.series_id:
                raise coded(
                    AlreadyImportedError(
                        f"bộ {name!r} đã có đúng sách này: tập {twin.id} (T{twin.ordinal})",
                        twin.id,
                    ),
                    "already_imported",
                    volume=twin.id,
                    ordinal=twin.ordinal,
                )


def _returns(
    conn: sqlite3.Connection,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    places: Mapping[int, tuple[int, int]],
    moved: Iterable[int],
) -> dict[int, repo.EventRow]:
    """Moved volumes going back to a series that still holds their notebook entries: the number
    they left there has had no other holder since."""
    found = {}
    for vid in moved:
        sid = places[vid][0]
        left = repo.last_departure(conn, volume_id=vid, series_id=sid)
        if left is None or any(v.ordinal == left.payload["ordinal"] for v in before[sid]):
            continue
        found[vid] = left
    return found


def _leave(
    conn: sqlite3.Connection,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    old: Mapping[int, repo.VolumeRow],
    moved: Collection[int],
    *,
    keep: Collection[int],
) -> None:
    """Record what each departing volume had, so moving it back restores it without paying.

    ``keep``: series that get an earlier notebook back. What it says about a volume is under the
    number of an earlier departure, not under the one it leaves now."""
    for vid in sorted(moved):
        v = old[vid]
        if v.series_id in keep:
            continue
        done = repo.phase1_done(conn, vid)
        prescan = repo.latest_event(conn, volume_id=vid, kind="prescan.done") if done else None
        repo.note_departure(
            conn,
            volume_id=vid,
            series_id=v.series_id,
            ordinal=v.ordinal,
            state={
                "prescan": prescan,
                "approved": repo.bible_approved(conn, vid),
                "status": v.status,
            },
        )
    # A notebook that only came along with volumes which have all left does not stay behind as if
    # it were the series' own, unless somebody worked on it.
    for sid in sorted({old[vid].series_id for vid in moved} - set(keep)):
        stay = [w.id for w in before[sid] if w.id not in moved]
        digests = {_came_with(conn, w.id, sid) for w in before[sid] if w.id in moved} - {None}
        if (
            stay
            and not any(_came_with(conn, vid, sid) for vid in stay)
            and load_bible(conn, sid).digest() in digests
        ):
            repo.delete_bible(conn, sid)
            repo.note_number_taken(conn, series_id=sid, ordinal=None)


def _came_with(conn: sqlite3.Connection, volume_id: int, series_id: int) -> str | None:
    """The digest of the notebook this volume brought to the series it is in, if it did."""
    came = repo.latest_event(conn, volume_id=volume_id, kind=CARRIED)
    return str(came["digest"]) if came and came["series_id"] == series_id else None


def _is_empty(bible: Bible) -> bool:
    """Nothing in it that the reader or Phase 1 chose, the settings included."""
    return bible == Bible(series=bible.series)


def _carry_notebooks(
    conn: sqlite3.Connection,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    old: Mapping[int, repo.VolumeRow],
    places: Mapping[int, tuple[int, int]],
    moved: Iterable[int],
    *,
    keep: Collection[int],
) -> set[int]:
    """A series without a notebook takes over that of a series which moves in as a whole; returns
    the series that did. Two such series at once: neither notebook would be right for both."""
    arriving: dict[int, set[int]] = {}
    for vid in moved:
        arriving.setdefault(places[vid][0], set()).add(old[vid].series_id)
    carried = set()
    for sid, sources in arriving.items():
        if sid in keep:
            continue
        whole = [
            src
            for src in sources
            if all(v.id in moved and places[v.id][0] == sid for v in before[src])
            and not _is_empty(load_bible(conn, src))
        ]
        if len(sources) != 1 or len(whole) != 1 or not _is_empty(load_bible(conn, sid)):
            continue
        src = whole[0]
        bible = load_bible(conn, src)
        moves = {v.ordinal: places[v.id][1] for v in before[src]}
        remapped = remap_volumes(bible, moves, bible.volumes_named() - set(moves))
        repo.save_bible_json(conn, sid, remapped.canonical_json())
        for v in before[src]:
            payload = {"series_id": sid, "digest": remapped.digest()}
            repo.add_event(conn, volume_id=v.id, kind=CARRIED, payload=payload)
        carried.add(sid)
    return carried


def _renumber_notebook(
    conn: sqlite3.Connection,
    series_id: int,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    places: Mapping[int, tuple[int, int]],
    came_back: Mapping[int, repo.EventRow],
) -> None:
    """Follow new numbers in the notebook of one series, and drop what belonged to a volume that
    left once its number goes to another one."""
    layout, after = _layouts(before, places, series_id)
    held = {number for vid, number in layout.items() if vid in after}  # by volumes that stay
    moves = {n: after[vid] for vid, n in layout.items() if vid in after and after[vid] != n}
    back = {
        int(came_back[vid].payload["ordinal"]): number
        for vid, (sid, number) in places.items()
        if sid == series_id and vid in came_back
    }
    final = {number for sid, number in places.values() if sid == series_id}
    # Entries for a number nobody had were brought in on purpose (``numbers.take_number``).
    taken = {
        n
        for n in final - held - set(back)
        if repo.number_vacated(conn, series_id=series_id, ordinal=n)
    }
    if not taken and all(n == to for n, to in {**moves, **back}.items()):
        return
    bible = load_bible(conn, series_id)
    remapped = remap_volumes(bible, {**moves, **back}, taken)
    changed = remapped != bible
    if changed:
        repo.save_snapshot(
            conn, series_id=series_id, digest=bible.digest(), data=bible.canonical_json()
        )
        repo.save_bible_json(conn, series_id, remapped.canonical_json())
    left = repo.departures(conn, series_id=series_id, ordinals=taken | set(moves))
    returned = [came_back[vid].id for vid in after if vid not in layout and vid in came_back]
    for number in sorted(taken | set(moves)):
        repo.note_number_taken(conn, series_id=series_id, ordinal=number)
    repo.add_event(
        conn,
        volume_id=None,
        kind=repo.SERIES_RENUMBERED,
        payload={
            "series_id": series_id,
            "before": _as_json(layout),
            "after": _as_json(after),
            "snapshot": bible.digest() if changed else None,
            "digest_after": remapped.digest(),
            "departures": sorted({e.id for e in left} | set(returned)),
        },
    )


def _layouts(
    before: Mapping[int, Sequence[repo.VolumeRow]],
    places: Mapping[int, tuple[int, int]],
    series_id: int,
) -> tuple[dict[int, int], dict[int, int]]:
    """The numbers in one series by volume id: now, and once everything is in its place."""
    now = {v.id: v.ordinal for v in before[series_id]}
    after = {vid: n for vid, n in now.items() if vid not in places}
    after |= {vid: n for vid, (sid, n) in places.items() if sid == series_id}
    return now, after


def _as_json(layout: Mapping[int, int]) -> dict[str, int]:
    return {str(vid): number for vid, number in sorted(layout.items())}


def _undone(
    conn: sqlite3.Connection,
    series_id: int,
    before: Mapping[int, Sequence[repo.VolumeRow]],
    places: Mapping[int, tuple[int, int]],
) -> repo.EventRow | None:
    """The renumbering this change takes back exactly, with a notebook nobody changed since.
    Following the numbers again would not do: what was released has no volume to follow."""
    now, after = _layouts(before, places, series_id)
    if now == after:
        return None
    digest = load_bible(conn, series_id).digest()
    for event in repo.renumberings_to(conn, series_id=series_id, digest=digest):
        if (event.payload["after"], event.payload["before"]) == (_as_json(now), _as_json(after)):
            return event
    return None


def _departures_of(conn: sqlite3.Connection, renumbering: repo.EventRow) -> list[repo.EventRow]:
    return [
        repo.get_event(conn, eid, kind=repo.SERIES_PLACE)
        for eid in renumbering.payload["departures"]
    ]


def _restore_notebook(
    conn: sqlite3.Connection,
    series_id: int,
    renumbering: repo.EventRow,
) -> None:
    """Put back the notebook from before a renumbering; volumes that had left by then find their
    entries again when they return."""
    if (digest := renumbering.payload["snapshot"]) is not None:
        repo.save_bible_json(conn, series_id, repo.load_snapshot(conn, digest))
    for left in _departures_of(conn, renumbering):
        if str(left.volume_id) not in renumbering.payload["before"]:
            state = _state_left(conn, left)
            repo.add_event(conn, volume_id=left.volume_id, kind=repo.SERIES_PLACE, payload=state)


def _state_left(conn: sqlite3.Connection, left: repo.EventRow) -> dict[str, Any]:
    """What a volume had when it left a series. Reset since then, it has not been read ahead."""
    if left.volume_id is None or not repo.reset_since(
        conn, volume_id=left.volume_id, event_id=left.id
    ):
        return left.payload
    return {**left.payload, "prescan": None, "approved": False, "status": "imported"}


def _resume_phase1(conn: sqlite3.Connection, volume_id: int, state: Mapping[str, Any]) -> None:
    if state.get("prescan") is None:
        return forget_phase1(conn, volume_id)
    repo.add_event(conn, volume_id=volume_id, kind="prescan.done", payload=state["prescan"])
    if state.get("approved"):
        repo.add_event(conn, volume_id=volume_id, kind="bible.approved", payload={})
    if (
        state.get("status") == "prescanned"
        and repo.get_volume(conn, volume_id).status == "imported"
    ):
        repo.set_volume_status(conn, volume_id, "prescanned")
    return None


# ------------------------------------------------------------------ whole series
def rename_series(settings: Settings, series_id: int, name: str) -> repo.SeriesRow:
    """Give a series another name; refuses one that another series on the shelf has."""
    name = unicodedata.normalize("NFC", " ".join(name.split()))
    if not name:
        raise coded(StoreError("tên bộ truyện đang trống"), "series_name_empty")
    with open_db(settings.db_path) as conn, transaction(conn):
        repo.get_series(conn, series_id)
        for other in repo.series_named(conn, name):
            if other.id == series_id:
                continue
            if repo.list_volumes(conn, series_id=other.id):
                raise coded(
                    StoreError(f"đã có bộ truyện tên {other.name!r}; hãy gộp hai bộ"),
                    "series_name_taken",
                    name=other.name,
                )
            # Nothing of it is on the shelf (its volumes moved or were removed), yet its row
            # holds the name: step aside, keeping its notebook.
            repo.rename_series(conn, other.id, f"{other.name} (cũ {other.id})")
        repo.rename_series(conn, series_id, name)
        return repo.get_series(conn, series_id)


def merge_plan(settings: Settings, series_id: int, into: int) -> Arrangement:
    """Every volume of a series placed in another one: under its own number where that is free,
    after the last one otherwise."""
    with open_db(settings.db_path) as conn:
        repo.get_series(conn, series_id)
        repo.get_series(conn, into)
        if series_id == into:
            raise coded(StoreError("không thể gộp một bộ vào chính nó"), "series_merge_self")
        coming = sorted(repo.list_volumes(conn, series_id=series_id), key=lambda v: v.ordinal)
        if not coming:
            raise coded(StoreError("bộ truyện này không còn tập nào"), "series_empty")
        taken = {v.ordinal for v in repo.list_volumes(conn, series_id=into)}
    free_after = max(taken | {v.ordinal for v in coming})
    places = []
    for v in coming:
        number = v.ordinal
        if number in taken:
            free_after += 1
            number = free_after
        taken.add(number)
        places.append(Place(volume_id=v.id, series_id=into, ordinal=number))
    return Arrangement(volumes=places)


def order_series(settings: Settings, series_ids: Sequence[int]) -> None:
    """Put the series in this order on the shelf; those left out come after."""
    with open_db(settings.db_path) as conn, transaction(conn):
        for sid in series_ids:
            repo.get_series(conn, sid)
        repo.set_series_positions(conn, series_ids)
