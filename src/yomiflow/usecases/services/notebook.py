"""The series notebook: view and save it, usage, term sets, style presets."""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel

from yomiflow.content.bible import style_presets, termsets
from yomiflow.content.bible import usage as bible_usage
from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import (
    Bible,
    bible_problems,
    changed_characters,
    former_narrators,
)
from yomiflow.engines.qa.checks import run_qa
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings

logger = logging.getLogger(__name__)


class BibleConflictError(StoreError):
    """The bible changed (a Phase 1 merge, another window) since the client read it."""


class BibleView(BaseModel):
    bible: Bible
    revision: str  # send it back with a replace: a concurrent change is refused, not lost
    approved: bool  # the queue translates this volume only once its bible is approved
    # Changed since their scenes of this volume were translated: a "bible-retranslate" job for
    # them, or dismissing, takes them off.
    pending_characters: list[str]


class BibleSaved(BaseModel):
    revision: str
    changed_characters: list[str]  # their scenes need a "bible-retranslate" job


def bible_view(settings: Settings, volume_id: int) -> BibleView:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        return BibleView(
            bible=bible,
            revision=bible.digest(),
            approved=repo.bible_approved(conn, volume_id),
            # A character deleted since matches no scene: there is nothing to redo for it.
            pending_characters=[
                cid
                for cid in repo.pending_bible_changes(conn, volume_id)
                if bible.by_id(cid) is not None
            ],
        )


def dismiss_bible_changes(
    settings: Settings, volume_id: int, characters: Sequence[str]
) -> BibleView:
    """The reader keeps these characters' scenes as they are; the next change offers again."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)
        with transaction(conn):
            repo.close_bible_changes(conn, volume_id, characters, upto=repo.last_event_id(conn))
    return bible_view(settings, volume_id)


def _note_changes(conn: sqlite3.Connection, volume_id: int, old: Bible, saved: Bible) -> list[str]:
    """Characters an edit changed, remembered with the edit until their scenes are redone."""
    changed = sorted(changed_characters(old, saved))
    told = former_narrators(old, saved, repo.get_volume(conn, volume_id).ordinal)
    repo.note_bible_change(conn, volume_id, changed, narrated=told)
    return changed


def _check_again(conn: sqlite3.Connection, volume_id: int) -> None:
    """The free checks after an edit: a term just added is missing in lines already translated.

    Never the lines still to be translated, or translated again. A notebook is often written
    before the volume is, and each of its lines would be listed as missing."""
    segs = [
        s
        for s in repo.list_segments(conn, volume_id=volume_id)
        if any(map(str.isalpha, s.plain_text))
    ]
    trs = repo.get_translations(conn, [s.id for s in segs])
    ready = [sid for sid, tr in trs.items() if tr.flag not in repo.OLD_TEXT_FLAGS]
    if ready:
        # Findings about the volume, not a line, only when all of it is there.
        run_qa(conn, volume_id, segment_ids=None if len(ready) == len(segs) else ready)


def replace_bible(
    settings: Settings, volume_id: int, bible: Bible, *, revision: str | None
) -> BibleSaved:
    """Save an edited bible unless it changed since ``revision`` was read (BibleConflictError).

    The legacy PUT overwrote blindly, so a Phase 1 merge landing while the user edited was lost.
    ``revision=None`` is a deliberate overwrite (`bible-import` of a whole file); the structural
    checks apply either way.
    """
    if problems := bible_problems(bible):
        raise coded(
            ValueError("sổ tay không hợp lệ: " + "; ".join(problems[:5])),
            "bible_invalid",
            problems="; ".join(problems[:5]),
        )
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            old = load_bible(conn, vol.series_id)
            if revision is not None and old.digest() != revision:
                raise coded(
                    BibleConflictError("sổ tay đã đổi từ lúc bạn mở; tải lại rồi sửa tiếp"),
                    "bible_changed",
                )
            save_bible(conn, vol.series_id, bible)
            # Read back under the write lock: a Phase 1 merge waiting on it would otherwise be
            # read here, and its revision handed out would let the next PUT overwrite it.
            saved = load_bible(conn, vol.series_id)  # codes are assigned on save
            changed = _note_changes(conn, volume_id, old, saved)
        _check_again(conn, volume_id)
    return BibleSaved(revision=saved.digest(), changed_characters=changed)


class EntryUsageView(BaseModel):
    kind: Literal["character", "term"]
    key: str
    label: str
    target: str
    hits: int
    missing: int | None


class NestedNameView(BaseModel):
    inner: str
    outer: str
    inner_entry: str
    outer_entry: str


class NotebookUsage(BaseModel):
    """Per-entry line counts for one volume, plus names nested inside other entries' names."""

    entries: list[EntryUsageView]
    nested: list[NestedNameView]


class EntryLine(BaseModel):
    segment_id: int
    chapter_id: int
    ordinal: int
    source: str
    text: str | None  # None = not translated yet


def notebook_usage(settings: Settings, volume_id: int) -> NotebookUsage:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        segs = repo.list_segments(conn, volume_id=volume_id)
        trs = repo.get_translations(conn, [s.id for s in segs])
    return NotebookUsage(
        entries=[EntryUsageView(**vars(u)) for u in bible_usage.usage(bible, segs, trs)],
        nested=[NestedNameView(**vars(n)) for n in bible_usage.nested_names(bible)],
    )


def notebook_lines(
    settings: Settings, volume_id: int, kind: Literal["character", "term"], key: str, *, limit: int
) -> list[EntryLine]:
    """The volume's lines mentioning one notebook entry (NotFoundError if it is not there)."""
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        bible = load_bible(conn, vol.series_id)
        segs = bible_usage.lines_with(
            bible, kind, key, repo.list_segments(conn, volume_id=volume_id)
        )
        if segs is None:
            raise coded(
                NotFoundError(f"mục sổ tay {kind} {key!r}"),
                "notebook_entry_missing",
                kind=kind,
                key=key,
            )
        segs = segs[:limit]
        trs = repo.get_translations(conn, [s.id for s in segs])
    return [
        EntryLine(
            segment_id=s.id,
            chapter_id=s.chapter_id,
            ordinal=s.ordinal,
            source=s.plain_text,
            text=tr.text if (tr := trs.get(s.id)) else None,
        )
        for s in segs
    ]


class TermsetView(BaseModel):
    name: str
    entries: int  # -1 = the file cannot be read (shown so the user can fix it)


class TermsetImported(BaseModel):
    added: list[str]
    skipped: list[str]  # already in the notebook: kept as reviewed
    revision: str


def list_termsets(settings: Settings) -> list[TermsetView]:
    found = termsets.list_termsets(settings.data_dir)
    return [TermsetView(name=t.name, entries=t.entries) for t in found]


def import_termset(settings: Settings, volume_id: int, name: str) -> TermsetImported:
    """Add a shared set's entries the series glossary lacks; existing entries are never changed.

    Add-only, so it merges under the write lock instead of asking for a revision: a concurrent
    edit or Phase 1 merge is kept, never overwritten.
    """
    path = termsets.termset_path(settings.data_dir, name)
    if not path.is_file():
        raise coded(NotFoundError(f"bộ thuật ngữ {path.stem!r}"), "termset_missing", name=path.stem)
    entries = termsets.read_termset(path)
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        with transaction(conn):
            bible = load_bible(conn, vol.series_id)
            merged = termsets.merge_terms(bible, entries)
            if merged.added:
                save_bible(conn, vol.series_id, bible)
            revision = load_bible(conn, vol.series_id).digest()
    logger.info("termset %s → series %d: +%d", name, vol.series_id, len(merged.added))
    return TermsetImported(added=merged.added, skipped=merged.skipped, revision=revision)


def export_termset(
    settings: Settings, volume_id: int, name: str, *, overwrite: bool = False
) -> TermsetView:
    """Save the series glossary as a shared set (FileExistsError unless ``overwrite``)."""
    path = termsets.termset_path(settings.data_dir, name)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
    if path.exists() and not overwrite:
        raise coded(
            FileExistsError(f"bộ thuật ngữ {path.stem!r} đã có; chọn tên khác hoặc ghi đè"),
            "termset_exists",
            name=path.stem,
        )
    entries = [g for g in bible.glossary if g.target]
    termsets.write_termset(path, entries)
    return TermsetView(name=path.stem, entries=len(entries))


class StylePresetView(BaseModel):
    name: str
    label: str
    text: str
    builtin: bool


def list_style_presets(settings: Settings) -> list[StylePresetView]:
    return [StylePresetView(**vars(p)) for p in style_presets.list_presets(settings.data_dir)]


def save_style_preset(settings: Settings, name: str, text: str) -> StylePresetView:
    return StylePresetView(**vars(style_presets.save_preset(settings.data_dir, name, text)))


def delete_style_preset(settings: Settings, name: str) -> None:
    if not style_presets.delete_preset(settings.data_dir, name):
        raise coded(NotFoundError(f"mẫu văn phong {name!r}"), "preset_missing", name=name)


def apply_style_preset(
    settings: Settings,
    volume_id: int,
    name: str,
    *,
    revision: str,
    mode: Literal["replace", "append"] = "replace",
) -> BibleSaved:
    """Fill the series' style notes from a preset (the reviewer edits them further).

    Same revision check as a notebook save: notes typed since ``revision`` are not lost.
    """
    preset = style_presets.get_preset(settings.data_dir, name)
    if preset is None:
        raise coded(NotFoundError(f"mẫu văn phong {name!r}"), "preset_missing", name=name)
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, volume_id).series_id)
    old = bible.style_notes.strip()
    bible.style_notes = f"{old}\n\n{preset.text}" if mode == "append" and old else preset.text
    return replace_bible(settings, volume_id, bible, revision=revision)
