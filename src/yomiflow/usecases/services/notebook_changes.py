"""Changes to the notebook entry by entry, whoever wrote them (ADR-0014)."""

from __future__ import annotations

from collections.abc import Sequence

from pydantic import BaseModel

from yomiflow.content.bible.changes import NotebookChange, apply_changes, reshape_person
from yomiflow.content.bible.io import freeze, load_bible, save_bible
from yomiflow.content.bible.model import Bible, bible_problems
from yomiflow.engines.lines import parse_notes
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.address import address_rules
from yomiflow.usecases.services.notebook import (
    BibleConflictError,
    BibleSaved,
    _check_again,
    _differ_for_checks,
    _note_changes,
)


def change_notebook(
    settings: Settings, volume_id: int, changes: Sequence[NotebookChange], *, revision: str
) -> BibleSaved:
    """Add, edit or delete entries, all of them or none (BibleConflictError, ChangeError).

    Only the entries named are checked: a fault an older notebook already has does not keep the
    reader from editing the rest of it."""
    rules = address_rules()
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            if bible_problems(old):
                freeze(conn, vol.series_id, old)  # so that a deletion can be undone all the same
            save_bible(
                conn, vol.series_id, apply_changes(old, changes, volume=vol.ordinal, rules=rules)
            )
            saved = load_bible(conn, vol.series_id)  # codes are assigned on save
            changed = _note_changes(conn, volume_id, old, saved)
        if _differ_for_checks(old, saved):
            _check_again(conn, volume_id)
    return BibleSaved(revision=saved.digest(), changed_characters=changed)


class IdentityPreview(BaseModel):
    bible: Bible
    revision: str
    aliases: list[str]
    relations: list[str]
    conflicts: list[str]
    terms: list[str]
    dialogue: int
    narrations: int


def preview_identity(
    settings: Settings, volume_id: int, source: str, target: str, *, split: bool, revision: str
) -> IdentityPreview:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        old = load_bible(conn, vol.series_id)
        if old.digest() != revision:
            raise coded(
                BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                "bible_changed",
            )
        next_book, conflicts = reshape_person(old, source, target, split=split)
        person = old.by_id(source)
        assert person is not None
        aliases = [target] if split else person.names()
        names = {name.casefold() for name in aliases}
        terms = [
            g.source for g in old.glossary if names.intersection(n.casefold() for n in g.names())
        ]
        dialogue = 0
        for (notes,) in conn.execute(
            "SELECT t.notes FROM translation t JOIN segment s ON t.segment_id=s.id "
            "JOIN volume v ON s.volume_id=v.id "
            "WHERE v.series_id=? AND v.archived_at IS NULL AND t.notes!=''",
            (vol.series_id,),
        ):
            dialogue += len(
                {
                    note.utterance
                    for note in parse_notes(notes)
                    if any(old.character(ref) is person for ref in (note.speaker, note.addressee))
                }
            )
        return IdentityPreview(
            bible=next_book,
            revision=revision,
            aliases=aliases,
            terms=terms,
            dialogue=dialogue,
            narrations=sum(p.character == source for p in old.pov),
            relations=[
                f"{e.src} → {e.dst}: {e.self_term}/{e.other_term}"
                for e in [*old.edges, *old.proposals]
                if source in e.pair()
            ],
            conflicts=conflicts,
        )
