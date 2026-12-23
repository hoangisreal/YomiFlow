-- 0009_batch_job.sql: Persistent tracking for asynchronous Batch API jobs (Phase 4).
CREATE TABLE batch_job (
    id              INTEGER PRIMARY KEY,
    volume_id       INTEGER REFERENCES volume(id),
    provider        TEXT    NOT NULL,
    model           TEXT    NOT NULL,
    purpose         TEXT    NOT NULL,
    remote_id       TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'submitted'
                    CHECK (status IN ('submitted', 'in_progress', 'completed', 'failed', 'cancelled')),
    request_count   INTEGER NOT NULL DEFAULT 0,
    completed_count INTEGER NOT NULL DEFAULT 0,
    error           TEXT,
    created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX batch_job_volume_idx ON batch_job(volume_id);
CREATE INDEX batch_job_remote_idx ON batch_job(remote_id);
