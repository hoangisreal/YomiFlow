-- 0010_job_log.sql: persistent progress history for the app's job monitor.
CREATE TABLE job_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id      INTEGER NOT NULL REFERENCES job(id),
    at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    progress    REAL    NOT NULL,
    message     TEXT    NOT NULL
);
CREATE INDEX job_log_job_idx ON job_log(job_id, id);
