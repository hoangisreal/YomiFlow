-- 0008_qa_issue_autoincrement.sql: QA reruns delete open findings and insert fresh ones. Without
-- AUTOINCREMENT SQLite handed the deleted numbers out again, so a list loaded before the rerun
-- dismissed ("Bỏ qua") another finding under the same id. Rebuild the table so ids only grow.
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
CREATE TABLE qa_issue_new (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    volume_id   INTEGER NOT NULL REFERENCES volume(id),
    segment_id  INTEGER REFERENCES segment(id),
    severity    TEXT    NOT NULL CHECK (severity IN ('error', 'warning', 'dev')),
    code        TEXT    NOT NULL,
    message     TEXT    NOT NULL,
    resolved    INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1)),
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    fingerprint TEXT
);
INSERT INTO qa_issue_new (id, volume_id, segment_id, severity, code, message, resolved,
                          created_at, fingerprint)
SELECT id, volume_id, segment_id, severity, code, message, resolved, created_at, fingerprint
FROM qa_issue;
DROP TABLE qa_issue;
ALTER TABLE qa_issue_new RENAME TO qa_issue;
CREATE INDEX qa_issue_volume_idx ON qa_issue(volume_id);
CREATE INDEX qa_issue_fingerprint_idx ON qa_issue(volume_id, fingerprint) WHERE resolved = 1;
