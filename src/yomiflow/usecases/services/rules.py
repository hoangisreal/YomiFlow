"""Find and replace, and the replacement rules a series keeps."""

from __future__ import annotations

import contextlib
import sqlite3
from typing import Literal

from pydantic import BaseModel, Field

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate import rules as replace_rules
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.shared.errors import Params, code_of
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.replace import (
    MAX_REPLACEMENTS,
    Replacement,
    apply_replacements,
    find_replacements,
)
from yomiflow.usecases.services.locks import volume_lock


class ReplaceQuery(BaseModel):
    # At least one visible character: a blank search would touch every line with a space.
    find: str = Field(min_length=1, pattern=r"\S")
    replace: str = ""
    scope: Literal["volume", "series"] = "volume"
    ignore_case: bool = False
    whole_word: bool = False


class ReplacePreview(BaseModel):
    matches: list[Replacement]  # ``error`` set = cannot be applied (placeholders would break)
    truncated: bool  # more than MAX_REPLACEMENTS: narrow the search


class ReplaceApplied(BaseModel):
    applied: int
    skipped: int  # invalid, or the text changed since the preview
    preview: ReplacePreview  # what still matches afterwards


def _replace_volumes(conn: sqlite3.Connection, volume_id: int, scope: str) -> list[int]:
    vol = repo.get_volume(conn, volume_id)
    if scope != "series":
        return [vol.id]
    return [v.id for v in repo.list_volumes(conn, series_id=vol.series_id)]  # active ones only


def find_replace(settings: Settings, volume_id: int, q: ReplaceQuery) -> ReplacePreview:
    """Translations containing ``q.find`` (literal) and what a replace would make of them."""
    with open_db(settings.db_path) as conn:
        found = find_replacements(
            conn,
            _replace_volumes(conn, volume_id, q.scope),
            q.find,
            q.replace,
            ignore_case=q.ignore_case,
            whole_word=q.whole_word,
        )
    return ReplacePreview(matches=found, truncated=len(found) >= MAX_REPLACEMENTS)


def apply_replace(
    settings: Settings,
    volume_id: int,
    q: ReplaceQuery,
    segment_ids: list[int],
    *,
    lock: bool = False,
    before: dict[int, str] | None = None,
) -> ReplaceApplied:
    """Apply a previewed replace to the picked lines; ``lock`` makes them hand edits.

    The targets are recomputed from the query here; ``segment_ids`` only narrows them, so a
    stale page cannot write lines the search no longer matches. ``before``: the text the preview
    showed for each line; one that reads differently by now is skipped.
    """
    picked = set(segment_ids)
    with open_db(settings.db_path) as conn:
        volumes = _replace_volumes(conn, volume_id, q.scope)
        for v in volumes:
            repo.require_active(conn, v)
    # Every touched volume's lock (StoreError → 409 if a run holds one): a job running there
    # would pay for lines the hand edits then lock away.
    with contextlib.ExitStack() as locks, open_db(settings.db_path) as conn:
        for v in volumes:
            locks.enter_context(volume_lock(settings, v))
        found = find_replacements(
            conn, volumes, q.find, q.replace, ignore_case=q.ignore_case, whole_word=q.whole_word
        )
        shown = before or {}
        chosen = [
            m
            for m in found
            if m.segment_id in picked and shown.get(m.segment_id, m.before) == m.before
        ]
        applied, skipped = apply_replacements(conn, chosen, lock=lock)
        skipped += len(picked - {m.segment_id for m in chosen})
        for v in {m.volume_id for m in chosen}:
            run_qa(conn, v, segment_ids=[m.segment_id for m in chosen if m.volume_id == v])
    return ReplaceApplied(
        applied=applied, skipped=skipped, preview=find_replace(settings, volume_id, q)
    )


class RuleInput(BaseModel):
    """Editable fields of a post-translation replacement rule."""

    pattern: str = Field(max_length=replace_rules.MAX_PATTERN_LEN)
    replacement: str = Field(default="", max_length=replace_rules.MAX_REPLACEMENT_LEN)
    is_regex: bool = False
    case_sensitive: bool = False
    enabled: bool = True
    note: str = ""


class RuleProblem(BaseModel):
    """Why a stored rule is skipped on every line (:func:`replace_rules.problem_of`)."""

    detail: str
    code: str | None = None
    params: Params = Field(default_factory=dict)


class RuleView(repo.RuleRow):
    problem: RuleProblem | None = None


class RulesView(BaseModel):
    series_id: int
    rules: list[RuleView]  # global (series_id None) first, then this series', each in order


class RuleChangeView(BaseModel):
    segment_id: int
    before: str
    after: str
    rule_ids: list[int]


class RulesApplied(BaseModel):
    written: bool  # False = preview only
    changes: list[RuleChangeView]


def list_rules(settings: Settings, volume_id: int) -> RulesView:
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id
        rows = repo.list_rules(conn, series_id=series_id)
    return RulesView(series_id=series_id, rules=[_rule_view(r) for r in rows])


def _rule_view(row: repo.RuleRow) -> RuleView:
    problem: RuleProblem | None = None
    if (err := replace_rules.problem_of(row)) is not None:
        code, params = code_of(err) or (None, {})
        problem = RuleProblem(detail=str(err), code=code, params=params)
    return RuleView(**row.model_dump(), problem=problem)


def add_rule(
    settings: Settings, volume_id: int, body: RuleInput, *, scope: Literal["global", "series"]
) -> repo.RuleRow:
    """Append a rule; ``global`` applies to every series. ``RuleError`` (a ValueError) if broken."""
    with open_db(settings.db_path) as conn:
        series_id = repo.get_volume(conn, volume_id).series_id if scope == "series" else None
        rule_id = replace_rules.add_rule(conn, series_id=series_id, **body.model_dump())
        return repo.get_rule(conn, rule_id)


def edit_rule(
    settings: Settings, rule_id: int, body: RuleInput, *, ordinal: int | None = None
) -> repo.RuleRow:
    with open_db(settings.db_path) as conn:
        old = repo.get_rule(conn, rule_id)
        new = old.model_copy(
            update={**body.model_dump(), "ordinal": old.ordinal if ordinal is None else ordinal}
        )
        replace_rules.edit_rule(conn, new)
        return repo.get_rule(conn, rule_id)


def delete_rule(settings: Settings, rule_id: int) -> None:
    with open_db(settings.db_path) as conn:
        repo.delete_rule(conn, rule_id)


def apply_rules(settings: Settings, volume_id: int, *, write: bool) -> RulesApplied:
    """Preview (``write=False``) or apply the current rules to the volume's machine text.

    Writing runs under the volume lock (a CLI job in another process must not interleave with
    it) and re-runs QA on the changed lines; hand edits are never in the list.
    """

    def run(conn: sqlite3.Connection) -> RulesApplied:
        changes = replace_rules.apply_rules_to_volume(conn, volume_id, write=write)
        if write and changes:
            run_qa(conn, volume_id, segment_ids=[c.segment_id for c in changes])
        return RulesApplied(
            written=write,
            changes=[
                RuleChangeView(
                    segment_id=c.segment_id,
                    before=c.before,
                    after=c.after,
                    rule_ids=list(c.rule_ids),
                )
                for c in changes
            ],
        )

    if not write:
        with open_db(settings.db_path) as conn:
            repo.get_volume(conn, volume_id)
            return run(conn)
    with volume_lock(settings, volume_id), open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        return run(conn)
