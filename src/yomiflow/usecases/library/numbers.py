"""A volume number changing hands (ADR-0028): the notebook's entries about its former holder must
not pass for the newcomer's."""

import sqlite3

from yomiflow.content.bible.io import load_bible
from yomiflow.content.bible.model import remap_volumes
from yomiflow.infra.store import repo


def take_number(conn: sqlite3.Connection, *, series_id: int, ordinal: int) -> None:
    """A volume joins the series under a free number. Entries for a number nobody ever had stay:
    a notebook may be brought in before its volumes."""
    if not repo.number_vacated(conn, series_id=series_id, ordinal=ordinal):
        return
    repo.note_number_taken(conn, series_id=series_id, ordinal=ordinal)
    bible = load_bible(conn, series_id)
    released = remap_volumes(bible, {}, {ordinal})
    if released != bible:
        # A snapshot first, as before every change that cannot be worked out backwards.
        repo.save_snapshot(
            conn, series_id=series_id, digest=bible.digest(), data=bible.canonical_json()
        )
        repo.save_bible_json(conn, series_id, released.canonical_json())


def forget_phase1(conn: sqlite3.Connection, volume_id: int) -> None:
    """The series' notebook knows nothing of this volume: read it ahead before translating. The
    chapters' own checkpoints stay, so only the merge into the notebook is paid again."""
    if repo.phase1_done(conn, volume_id):
        repo.add_event(conn, volume_id=volume_id, kind=repo.PRESCAN_RESTART, payload={})
    if repo.get_volume(conn, volume_id).status == "prescanned":
        repo.set_volume_status(conn, volume_id, "imported")
