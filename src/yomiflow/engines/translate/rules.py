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

from yomiflow.content.segment.placeholder import from_searchable, to_searchable
from yomiflow.engines.lines import check_line
from yomiflow.engines.translate.regex_safety import is_unsafe
from yomiflow.infra.store import repo
from yomiflow.infra.store.errors import HumanLockedError
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

Rule = repo.RuleRow
MAX_PATTERN_LEN = 500
MAX_REPLACEMENT_LEN = 1000


class RuleError(ValueError):
    """A rule that cannot run: empty pattern, invalid regex or replacement template."""


@dataclass(frozen=True, slots=True)
class CompiledRule:
    rule: Rule
    pattern: re.Pattern[str]


@dataclass(frozen=True, slots=True)
class RuleChange:
    segment_id: int
    before: str
    after: str
    rule_ids: tuple[int, ...]


def _compile(rule: Rule) -> re.Pattern[str]:
    if len(rule.pattern) > MAX_PATTERN_LEN:
        raise coded(
            RuleError(f"mẫu tìm quá dài (tối đa {MAX_PATTERN_LEN} ký tự)"),
            "rule_pattern_too_long",
            limit=MAX_PATTERN_LEN,
        )
    if len(rule.replacement) > MAX_REPLACEMENT_LEN:
        raise coded(
            RuleError(f"chuỗi thay thế quá dài (tối đa {MAX_REPLACEMENT_LEN} ký tự)"),
            "rule_replacement_too_long",
            limit=MAX_REPLACEMENT_LEN,
        )
    flags = 0 if rule.case_sensitive else re.IGNORECASE
    # Rules run on text as the reader sees it. In a regex only an entity typed the way the text
    # is stored needs that; a bare "<" is syntax ("(?<=…)") or a placeholder.
    source = (
        rule.pattern.replace("&amp;", "&")
        if rule.is_regex
        else re.escape(to_searchable(rule.pattern))
    )
    try:
        pattern = re.compile(source, flags)
        unsafe = rule.is_regex and is_unsafe(source)
    except re.error as exc:
        raise coded(
            RuleError(f"biểu thức chính quy sai: {exc}"), "rule_bad_regex", reason=str(exc)
        ) from exc
    if unsafe:
        raise coded(
            RuleError("biểu thức chính quy có nguy cơ chạy quá chậm (phần lặp lồng hoặc sát nhau)"),
            "rule_unsafe_regex",
        )
    return pattern


def problem_of(rule: Rule) -> RuleError | None:
    """Why a stored rule does not run: one saved before a check existed is skipped on every
    line, and nothing but this says so to its owner."""
    try:
        validate(rule)
    except RuleError as exc:
        return exc
    return None


def compile_rules(rules: Sequence[Rule]) -> list[CompiledRule]:
    """Pre-compile enabled rules once for a batch of segments; skips invalid rules with a log."""
    compiled: list[CompiledRule] = []
    for rule in rules:
        if not rule.enabled:
            continue
        try:
            compiled.append(CompiledRule(rule, _compile(rule)))
        except RuleError as exc:
            logger.warning("bỏ qua quy tắc thay thế %d: %s", rule.id, exc)
    return compiled


def validate(rule: Rule) -> None:
    """Raise :class:`RuleError` unless the rule can run safely on any text."""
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
    shown, new = to_searchable(text), rule.replacement.replace("&amp;", "&")
    # A plain rule's replacement is literal text: "\1" stays "\1", not a group reference.
    after = pattern.sub(new if rule.is_regex else lambda _m: new, shown)
    return text if after == shown else from_searchable(after)


def apply_rules(
    source: str, text: str, rules: Sequence[Rule | CompiledRule]
) -> tuple[str, list[int]]:
    """``text`` after the enabled rules in order, and the ids of the rules that changed it."""
    used: list[int] = []
    for entry in rules:
        if isinstance(entry, CompiledRule):
            rule, pattern = entry.rule, entry.pattern
        else:
            rule = entry
            if not rule.enabled:
                continue
            try:
                pattern = _compile(rule)
            except RuleError as exc:
                logger.warning("bỏ qua quy tắc thay thế %d: %s", rule.id, exc)
                continue
        try:
            candidate = _sub(rule, pattern, text)
        except (re.error, IndexError) as exc:
            logger.warning("bỏ qua quy tắc thay thế %d: %s", rule.id, exc)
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
    rules = compile_rules(rules_for_volume(conn, volume_id))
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
