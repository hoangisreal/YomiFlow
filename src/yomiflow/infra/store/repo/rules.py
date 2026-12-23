"""Replacement rules of a series or volume."""

from __future__ import annotations

import sqlite3

from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.infra.store.repo.rows import RuleRow, nfc, one_row

_RULE_SELECT = (
    "SELECT id, series_id, ordinal, pattern, replacement, is_regex, case_sensitive, enabled, note "
    "FROM replace_rule "
)


def list_rules(conn: sqlite3.Connection, *, series_id: int | None) -> list[RuleRow]:
    """Global rules then the series' own, each in their order (``series_id`` None: global only)."""
    rows = conn.execute(
        _RULE_SELECT + "WHERE series_id IS NULL OR series_id = ? "
        "ORDER BY series_id IS NOT NULL, ordinal, id",
        (series_id,),
    ).fetchall()
    return [RuleRow(**dict(r)) for r in rows]


def get_rule(conn: sqlite3.Connection, rule_id: int) -> RuleRow:
    row = conn.execute(_RULE_SELECT + "WHERE id = ?", (rule_id,)).fetchone()
    return RuleRow(**dict(one_row(row, f"quy tắc {rule_id}")))


def insert_rule(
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
    """Append a rule at the end of its scope. Validate it first (``translate.rules.add_rule``)."""
    with transaction(conn):
        nxt = conn.execute(
            "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM replace_rule WHERE series_id IS ?",
            (series_id,),
        ).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO replace_rule (series_id, ordinal, pattern, replacement, is_regex, "
            "case_sensitive, enabled, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                series_id,
                nxt,
                nfc(pattern),
                nfc(replacement),
                int(is_regex),
                int(case_sensitive),
                int(enabled),
                note,
            ),
        )
        return int(cur.lastrowid or 0)


def update_rule(conn: sqlite3.Connection, rule: RuleRow) -> None:
    """Rewrite every editable field of an existing rule (validate it first)."""
    with transaction(conn):
        changed = conn.execute(
            "UPDATE replace_rule SET ordinal = ?, pattern = ?, replacement = ?, is_regex = ?, "
            "case_sensitive = ?, enabled = ?, note = ? WHERE id = ?",
            (
                rule.ordinal,
                nfc(rule.pattern),
                nfc(rule.replacement),
                int(rule.is_regex),
                int(rule.case_sensitive),
                int(rule.enabled),
                rule.note,
                rule.id,
            ),
        ).rowcount
    if not changed:
        raise NotFoundError(f"quy tắc {rule.id}")


def delete_rule(conn: sqlite3.Connection, rule_id: int) -> None:
    with transaction(conn):
        if not conn.execute("DELETE FROM replace_rule WHERE id = ?", (rule_id,)).rowcount:
            raise NotFoundError(f"quy tắc {rule_id}")
