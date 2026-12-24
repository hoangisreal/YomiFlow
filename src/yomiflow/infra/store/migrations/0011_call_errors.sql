-- 0011_call_errors.sql: enough about a failed call to fix it, and the replies the app rejected.
ALTER TABLE llm_call ADD COLUMN error_code TEXT;
ALTER TABLE llm_call ADD COLUMN error_detail TEXT;
ALTER TABLE llm_call ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1;
ALTER TABLE llm_call ADD COLUMN chapter_id INTEGER;
ALTER TABLE llm_call ADD COLUMN scene_id INTEGER;

-- What a model said when the app could not use it. It can hold the book's text, so it stays in
-- this database and never goes to a log file.
CREATE TABLE bad_reply (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    volume_id   INTEGER REFERENCES volume(id),
    chapter_id  INTEGER,
    scene_id    INTEGER,
    purpose     TEXT    NOT NULL,
    provider    TEXT    NOT NULL,
    model       TEXT    NOT NULL,
    problem     TEXT    NOT NULL,
    reply       TEXT    NOT NULL
);
CREATE INDEX bad_reply_volume_idx ON bad_reply(volume_id, id);
