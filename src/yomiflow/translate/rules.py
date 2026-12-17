"""Post-translation replacement rules (ADR-0014).

A rule rewrites **machine** text after every translation write (translate, retranslate,
fix-pronouns, refine) and on demand over a volume. It never touches a hand edit: the engine
skips locked rows and :func:`apply_rules_to_volume` only reads machine origins, with the store's
``human_locked`` guard as the last layer. A rule whose result breaks the line's placeholders is
dropped for that line, so a careless pattern (``t1``) cannot corrupt the EPUB markup.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from yomiflow.errors import coded
from yomiflow.store import repo
from yomiflow.store.errors import HumanLockedError
from yomiflow.translate.parse import check_line

logger = logging.getLogger(__name__)

Rule = repo.RuleRow


class RuleError(ValueError):
    """A rule that cannot run: empty pattern, invalid regex or replacement template."""


@dataclass(frozen=True, slots=True)
class RuleChange:
    segment_id: int
    before: str
    after: str
    rule_ids: tuple[int, ...]


def _compile(rule: Rule) -> re.Pattern[str]:
    flags = 0 if rule.case_sensitive else re.IGNORECASE
    source = rule.pattern if rule.is_regex else re.escape(rule.pattern)
    try:
        return re.compile(source, flags)
    except re.error as exc:
        raise coded(
            RuleError(f"biểu thức chính quy sai: {exc}"), "rule_bad_regex", reason=str(exc)
        ) from exc


def validate(rule: Rule) -> None:
    """Raise :class:`RuleError` unless the rule can run on any text."""
    if not rule.pattern:
        raise coded(RuleError("mẫu tìm không được để trống"), "rule_empty_pattern")
    pattern = _compile(rule)
    if rule.is_regex:
        # Python checks the template even without a match; an unknown group *name* raises
        # IndexError rather than re.error, so both must be caught here and not mid-job.
        try:
            pattern.sub(rule.replacement, "")
        except (re.error, IndexError) as exc:
            raise coded(
                RuleError(f"chuỗi thay thế sai: {exc}"), "rule_bad_replacement", reason=str(exc)
            ) from exc


def _sub(rule: Rule, pattern: re.Pattern[str], text: str) -> str:
    if rule.is_regex:
        return pattern.sub(rule.replacement, text)
    # A plain rule's replacement is literal text: "\1" stays "\1", not a group reference.
    return pattern.sub(lambda _m: rule.replacement, text)


def apply_rules(source: str, text: str, rules: Sequence[Rule]) -> tuple[str, list[int]]:
    """``text`` after the enabled rules in order, and the ids of the rules that changed it."""
    used: list[int] = []
    for rule in rules:
        if not rule.enabled:
            continue
        try:
            candidate = _sub(rule, _compile(rule), text)
        except (RuleError, re.error, IndexError) as exc:
            logger.warning("replacement rule %d skipped: %s", rule.id, exc)
            continue
        if candidate == text:
            continue
        if check_line(source, candidate) is not None:
            logger.info("replacement rule %d would break placeholders; skipped", rule.id)
            continue
        text = candidate
        used.append(rule.id)
    return text, used


def add_rule(
    conn: sqlite3.Connection,
    *,
    series_id: int | None,
    pattern: str,
    replacement: str,
    is_regex: bool = False,
    case_sensitive: bool = False,
    enabled: bool = True,
    note: str = "",
) -> int:
    """Validate then store a rule at the end of its scope (global when ``series_id`` is None)."""
    validate(
        Rule(
            id=0,
            series_id=series_id,
            ordinal=0,
            pattern=pattern,
            replacement=replacement,
            is_regex=is_regex,
            case_sensitive=case_sensitive,
            enabled=enabled,
            note=note,
        )
    )
    return repo.insert_rule(
        conn,
        series_id=series_id,
        pattern=pattern,
        replacement=replacement,
        is_regex=is_regex,
        case_sensitive=case_sensitive,
        enabled=enabled,
        note=note,
    )


def edit_rule(conn: sqlite3.Connection, rule: Rule) -> None:
    validate(rule)
    repo.update_rule(conn, rule)


def rules_for_volume(conn: sqlite3.Connection, volume_id: int) -> list[Rule]:
    return repo.list_rules(conn, series_id=repo.get_volume(conn, volume_id).series_id)


def apply_rules_to_volume(
    conn: sqlite3.Connection, volume_id: int, *, write: bool
) -> list[RuleChange]:
    """Changes the current rules make to the volume's machine text; written when ``write``.

    Rules are recomputed from the model's own text (``base_text``), never from text they already
    rewrote: running this twice changes nothing the second time, and a disabled or deleted rule
    is undone. The rewrite keeps origin, model and notes: it stays machine text (not locked).
    """
    rules = rules_for_volume(conn, volume_id)
    segs = repo.list_segments(conn, volume_id=volume_id)
    trs = repo.get_translations(conn, [s.id for s in segs])
    changes: list[RuleChange] = []
    for seg in segs:
        tr = trs.get(seg.id)
        if tr is None or tr.human_locked or tr.origin not in repo.MACHINE_ORIGINS:
            continue
        after, used = apply_rules(seg.source_text, tr.base_text, rules)
        if after == tr.text:
            continue
        change = RuleChange(seg.id, tr.text, after, tuple(used))
        if not write:
            changes.append(change)
            continue
        try:
            repo.write_machine_translation(
                conn,
                segment_id=seg.id,
                text=after,
                origin=tr.origin,
                model=tr.model,
                cache_key=tr.cache_key,
                notes=tr.notes,
                flag=tr.flag,
                raw_text=tr.base_text,
            )
        except HumanLockedError:
            logger.info("segment %d was locked meanwhile; rule not applied", seg.id)
            continue
        changes.append(change)
    return changes
