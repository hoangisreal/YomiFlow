-- 0006_job_outcome.sql: how a finished job ended, as data (ADR-0011).
-- `message` stays the human summary (Vietnamese, for the CLI and old clients); `outcome` is a
-- stable code and `outcome_data` its numbers, so the app decides and translates from them
-- instead of matching the wording. NULL outcome = a job from before this migration.
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
ALTER TABLE job ADD COLUMN outcome TEXT;
-- Always a JSON object: reading a job parses it, and one bad row would break the job stream.
ALTER TABLE job ADD COLUMN outcome_data TEXT NOT NULL DEFAULT '{}'
    -- CASE, not AND: json_type() raises on malformed text instead of returning false.
    CHECK (CASE WHEN json_valid(outcome_data) THEN json_type(outcome_data) = 'object' ELSE 0 END);
