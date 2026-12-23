-- 0007_qa_rule_off.sql: QA checks the reader switched off for one series (a series full of English
-- song titles does not want the leftover-English check). A row = that check is off; no row = on.
-- run_qa drops findings of these codes; integrity checks (placeholder, untranslated…) cannot be
-- switched off (qa.checks.SWITCHABLE_CODES).
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
CREATE TABLE qa_rule_off (
    series_id INTEGER NOT NULL REFERENCES series(id),
    code      TEXT    NOT NULL CHECK (code <> ''),
    PRIMARY KEY (series_id, code)
) WITHOUT ROWID;
