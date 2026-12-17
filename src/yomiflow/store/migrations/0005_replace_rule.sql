-- 0005_replace_rule.sql: post-translation replacement rules.
-- series_id NULL = global (every series); global rules run before series rules, each by ordinal.
-- Rules rewrite machine text only; hand edits are never touched (enforced by the write path).
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
CREATE TABLE replace_rule (
    id             INTEGER PRIMARY KEY,
    series_id      INTEGER REFERENCES series(id),
    ordinal        INTEGER NOT NULL,
    pattern        TEXT    NOT NULL CHECK (pattern <> ''),
    replacement    TEXT    NOT NULL,
    is_regex       INTEGER NOT NULL DEFAULT 0 CHECK (is_regex IN (0, 1)),
    case_sensitive INTEGER NOT NULL DEFAULT 0 CHECK (case_sensitive IN (0, 1)),
    enabled        INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    note           TEXT    NOT NULL DEFAULT '',
    created_at     TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX replace_rule_series ON replace_rule (series_id, ordinal);
-- Machine text before the rules ran (NULL = same as text). Rules are always computed from this,
-- so running them again, or after a rule is removed, never compounds ("Kei" -> "Keiichiichi").
ALTER TABLE translation ADD COLUMN raw_text TEXT;
