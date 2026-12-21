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
import re._parser as re_parser  # type: ignore[import-not-found]  # stdlib AST for ReDoS checks
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from yomiflow.errors import coded
from yomiflow.store import repo
from yomiflow.store.errors import HumanLockedError
from yomiflow.translate.parse import check_line

logger = logging.getLogger(__name__)

Rule = repo.RuleRow
MAX_PATTERN_LEN = 500
MAX_REPLACEMENT_LEN = 1000
_REPEAT_OPS = {re_parser.MAX_REPEAT, re_parser.MIN_REPEAT}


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


def _is_variable_repeat(av: Any) -> bool:
    min_count, max_count, _sub = av
    return bool(min_count != max_count)


def _has_variable_repeat(items: Sequence[tuple[Any, Any]]) -> bool:
    for op, av in items:
        if op in _REPEAT_OPS:
            if _is_variable_repeat(av) or _has_variable_repeat(av[2]):
                return True
        elif op == re_parser.SUBPATTERN:
            if _has_variable_repeat(av[3]):
                return True
        elif op == re_parser.BRANCH and any(_has_variable_repeat(b) for b in av[1]):
            return True
    return False


def _has_unsafe_backtracking(items: Sequence[tuple[Any, Any]], *, in_repeat: bool = False) -> bool:
    for op, av in items:
        if op in _REPEAT_OPS:
            variable = _is_variable_repeat(av)
            if in_repeat and variable:
                return True
            if _has_unsafe_backtracking(av[2], in_repeat=in_repeat or variable):
                return True
        elif op == re_parser.SUBPATTERN:
            if _has_unsafe_backtracking(av[3], in_repeat=in_repeat):
                return True
        elif op == re_parser.BRANCH:
            branches = av[1]
            if in_repeat and any(len(b) == 0 or _has_variable_repeat(b) for b in branches):
                return True
            if any(_has_unsafe_backtracking(b, in_repeat=in_repeat) for b in branches):
                return True
        elif op == re_parser.GROUPREF and in_repeat:
            return True
    return False


def _check_regex_safety(source: str) -> None:
    parsed = re_parser.parse(source)
    if _has_unsafe_backtracking(list(parsed)):
        raise coded(
            RuleError("biểu thức chính quy có nguy cơ chạy quá chậm (lặp lồng nhau)"),
            "rule_unsafe_regex",
        )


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
    source = rule.pattern if rule.is_regex else re.escape(rule.pattern)
    try:
        pattern = re.compile(source, flags)
        if rule.is_regex:
            _check_regex_safety(source)
        return pattern
    except re.error as exc:
        raise coded(
            RuleError(f"biểu thức chính quy sai: {exc}"), "rule_bad_regex", reason=str(exc)
        ) from exc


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
    if rule.is_regex:
        return pattern.sub(rule.replacement, text)
    # A plain rule's replacement is literal text: "\1" stays "\1", not a group reference.
    return pattern.sub(lambda _m: rule.replacement, text)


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
