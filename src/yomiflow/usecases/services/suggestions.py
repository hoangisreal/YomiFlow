"""Rules and glossary entries suggested from repeated hand edits."""

from __future__ import annotations

import sqlite3
from typing import Annotated

from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible, save_bible
from yomiflow.content.bible.model import GlossaryEntry
from yomiflow.engines.translate import rules as replace_rules
from yomiflow.engines.translate import suggest as edit_suggest
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import Settings

SUGGESTION_LIMIT = 50


class SuggestionsView(BaseModel):
    series_id: int
    edited_lines: int  # hand-edited lines compared (with the machine text they replaced)
    min_count: int
    suggestions: list[edit_suggest.Suggestion]


class SuggestionKey(BaseModel):
    """One suggestion, named by its change; the server finds it again, never trusting a rule
    or term sent by the page."""

    old: Annotated[str, Field(min_length=1, max_length=500)]
    new: Annotated[str, Field(max_length=500)]


def _suggestions(
    conn: sqlite3.Connection,
    series_id: int,
    *,
    min_count: int,
    only: tuple[str, str] | None = None,
) -> tuple[int, list[edit_suggest.Suggestion]]:
    edits = [
        edit_suggest.EditedLine(
            segment_id=e.segment_id,
            volume_id=e.volume_id,
            source_key=e.source_hash,
            source=e.plain_text,
            machine=e.machine_text,
            edited=e.text,
        )
        for e in repo.hand_edits(conn, series_id)
        if e.machine_text is not None
    ]
    machine = [
        edit_suggest.MachineLine(segment_id=m.segment_id, source=m.plain_text, text=m.text)
        for m in repo.machine_lines(conn, series_id)
    ]
    found = edit_suggest.suggest(
        edits,
        machine,
        rules=repo.list_rules(conn, series_id=series_id),
        glossary=load_bible(conn, series_id).glossary,
        dismissed=repo.dismissed_suggestions(conn, series_id),
        min_count=min_count,
        only=only,
    )
    return len(edits), found


def rule_suggestions(
    settings: Settings, volume_id: int, *, min_count: int = 2, limit: int = SUGGESTION_LIMIT
) -> SuggestionsView:
    """Corrections the reader made by hand again and again in the volume's series, as rules or
    notebook terms to add (free: no model call)."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        edited, found = _suggestions(conn, series_id, min_count=max(1, min_count))
    return SuggestionsView(
        series_id=series_id,
        edited_lines=edited,
        min_count=max(1, min_count),
        suggestions=found[:limit],
    )


def _find_suggestion(
    conn: sqlite3.Connection, series_id: int, key: SuggestionKey
) -> edit_suggest.Suggestion:
    # Count 1: a suggestion the page showed stays usable if a line was edited again meanwhile.
    # Only this change is computed: at count 1 every single edit of the series is a candidate.
    old, new = repo.nfc(key.old), repo.nfc(key.new)
    _edited, found = _suggestions(conn, series_id, min_count=1, only=(old, new))
    match = next((s for s in found if (s.old, s.new) == (old, new)), None)
    if match is None:
        raise coded(
            ValueError(f"không còn gợi ý “{key.old}” → “{key.new}” (đã có quy tắc hoặc đã bỏ qua)"),
            "suggestion_gone",
            old=key.old,
            new=key.new,
        )
    return match


def suggestion_to_rule(settings: Settings, volume_id: int, key: SuggestionKey) -> repo.RuleRow:
    """Add the suggestion as a series rule (whole word, case-sensitive). Like any rule it only
    rewrites machine text; the existing preview (``apply_rules``) shows what it changes."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        # One transaction: a double click cannot add the rule twice (the second finds it gone).
        with transaction(conn):
            found = _find_suggestion(conn, series_id, key)
            rule_id = replace_rules.add_rule(
                conn,
                series_id=series_id,
                **found.rule.model_dump(),
                note=f"gợi ý từ {found.count} bản sửa tay: “{found.old}” → “{found.new}”",
            )
        return repo.get_rule(conn, rule_id)


def suggestion_to_glossary(settings: Settings, volume_id: int, key: SuggestionKey) -> GlossaryEntry:
    """Put the suggestion in the series notebook as ``source_term`` → ``new`` (confirmed: the
    reader chose it). Only when the English term was found; the notebook steers new
    translations, it does not rewrite existing text (a rule does)."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        series_id = repo.get_volume(conn, volume_id).series_id
        with transaction(conn):
            found = _find_suggestion(conn, series_id, key)
            if found.source_term is None:
                raise coded(
                    ValueError(
                        f"không rõ từ tiếng Anh nào ứng với “{found.new}”; hãy thêm quy tắc"
                    ),
                    "suggestion_no_term",
                    new=found.new,
                )
            bible = load_bible(conn, series_id)
            term = found.source_term
            # The reader's choice replaces what the notebook said for the same English term.
            key_name = term.casefold()
            same = [
                g for g in bible.glossary if key_name in (n.strip().casefold() for n in g.names())
            ]
            entry = GlossaryEntry(
                source=same[0].source.strip() if same else term,
                target=found.new,
                category=same[0].category if same else "term",
                status="confirmed",
                note=same[0].note if same else "",
                aliases=same[0].aliases if same else [],
            )
            bible.glossary = [g for g in bible.glossary if g not in same] + [entry]
            save_bible(conn, series_id, bible)
    return entry


def dismiss_suggestion(settings: Settings, volume_id: int, key: SuggestionKey) -> None:
    """Never suggest this change again for the volume's series."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        repo.dismiss_suggestion(
            conn, volume_id=volume_id, series_id=series_id, old=key.old, new=key.new
        )
