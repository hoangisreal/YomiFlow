-- 0003_qa_fingerprint.sql: remember dismissed QA findings across QA runs.
-- fingerprint = hash(segment, code, message, current translation); a rerun skips findings whose
-- fingerprint was dismissed, and a changed translation yields a new fingerprint.
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
ALTER TABLE qa_issue ADD COLUMN fingerprint TEXT;
CREATE INDEX qa_issue_fingerprint_idx ON qa_issue(volume_id, fingerprint) WHERE resolved = 1;
