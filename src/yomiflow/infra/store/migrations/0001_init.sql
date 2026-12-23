-- 0001_init.sql: schema v1. The runner wraps this file in BEGIN/COMMIT.
CREATE TABLE series (
    id         INTEGER PRIMARY KEY,
    name       TEXT    NOT NULL UNIQUE,
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE volume (
    id            INTEGER PRIMARY KEY,
    series_id     INTEGER NOT NULL REFERENCES series(id),
    ordinal       INTEGER NOT NULL,
    title         TEXT    NOT NULL,
    source_path   TEXT    NOT NULL,
    source_sha256 TEXT    NOT NULL,
    status        TEXT    NOT NULL DEFAULT 'imported'
                  CHECK (status IN ('imported', 'prescanned', 'translating', 'translated')),
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (series_id, ordinal)
);
CREATE INDEX volume_series_idx ON volume(series_id);

CREATE TABLE chapter (
    id             INTEGER PRIMARY KEY,
    volume_id      INTEGER NOT NULL REFERENCES volume(id),
    ordinal        INTEGER NOT NULL,
    doc_path       TEXT    NOT NULL,
    title          TEXT    NOT NULL,
    token_estimate INTEGER NOT NULL,
    UNIQUE (volume_id, ordinal)
);
CREATE INDEX chapter_volume_idx ON chapter(volume_id);

CREATE TABLE scene (
    id             INTEGER PRIMARY KEY,
    chapter_id     INTEGER NOT NULL REFERENCES chapter(id),
    ordinal        INTEGER NOT NULL,
    token_estimate INTEGER NOT NULL,
    UNIQUE (chapter_id, ordinal)
);
CREATE INDEX scene_chapter_idx ON scene(chapter_id);

-- ordinal: 1-based position in the chapter (the short id the model sees);
-- doc_index: position in the XHTML document, used to find the block again at export.
CREATE TABLE segment (
    id          INTEGER PRIMARY KEY,
    volume_id   INTEGER NOT NULL REFERENCES volume(id),
    chapter_id  INTEGER NOT NULL REFERENCES chapter(id),
    scene_id    INTEGER NOT NULL REFERENCES scene(id),
    ordinal     INTEGER NOT NULL,
    doc_path    TEXT    NOT NULL,
    doc_index   INTEGER NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ('heading', 'text')),
    source_text TEXT    NOT NULL,
    plain_text  TEXT    NOT NULL,
    source_hash TEXT    NOT NULL,
    UNIQUE (volume_id, doc_path, doc_index),
    UNIQUE (chapter_id, ordinal)
);
CREATE INDEX segment_scene_idx ON segment(scene_id);
CREATE INDEX segment_hash_idx ON segment(source_hash);

CREATE TABLE utterance (
    id         INTEGER PRIMARY KEY,
    segment_id INTEGER NOT NULL REFERENCES segment(id),
    idx        INTEGER NOT NULL,
    kind       TEXT    NOT NULL CHECK (kind IN ('speech', 'thought')),
    text       TEXT    NOT NULL,
    UNIQUE (segment_id, idx)
);

CREATE TABLE translation (
    segment_id   INTEGER PRIMARY KEY REFERENCES segment(id),
    text         TEXT    NOT NULL,
    origin       TEXT    NOT NULL
                 CHECK (origin IN ('llm', 'fallback', 'cache', 'human', 'override')),
    model        TEXT,
    cache_key    TEXT,
    notes        TEXT    NOT NULL DEFAULT '',
    flag         TEXT,
    human_locked INTEGER NOT NULL DEFAULT 0 CHECK (human_locked IN (0, 1)),
    locked_at    TEXT,
    updated_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
-- Last guard layer: even a buggy UPDATE cannot replace hand-edited text with machine text.
CREATE TRIGGER translation_locked_no_machine_update BEFORE UPDATE ON translation
WHEN OLD.human_locked = 1 AND NEW.human_locked = 1 AND NEW.origin NOT IN ('human', 'override')
BEGIN SELECT RAISE(ABORT, 'translation is human_locked'); END;
CREATE TRIGGER translation_locked_no_delete BEFORE DELETE ON translation
WHEN OLD.human_locked = 1
BEGIN SELECT RAISE(ABORT, 'translation is human_locked'); END;

CREATE TABLE translation_attempt (
    id         INTEGER PRIMARY KEY,
    segment_id INTEGER NOT NULL REFERENCES segment(id),
    text       TEXT    NOT NULL,
    origin     TEXT    NOT NULL,
    model      TEXT,
    cache_key  TEXT,
    valid      INTEGER NOT NULL CHECK (valid IN (0, 1)),
    error      TEXT,
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX translation_attempt_segment_idx ON translation_attempt(segment_id);
CREATE TRIGGER translation_attempt_no_update BEFORE UPDATE ON translation_attempt
BEGIN SELECT RAISE(ABORT, 'translation_attempt is append-only'); END;
CREATE TRIGGER translation_attempt_no_delete BEFORE DELETE ON translation_attempt
BEGIN SELECT RAISE(ABORT, 'translation_attempt is append-only'); END;

-- Hand edits keyed by source text: re-imports and later volumes reuse them, locked.
CREATE TABLE human_override (
    series_id   INTEGER NOT NULL REFERENCES series(id),
    source_hash TEXT    NOT NULL,
    text        TEXT    NOT NULL,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (series_id, source_hash)
);

-- Machine output only; locked text never enters this table.
CREATE TABLE translation_cache (
    cache_key  TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    notes      TEXT NOT NULL DEFAULT '',
    model      TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE llm_call (
    id                INTEGER PRIMARY KEY,
    volume_id         INTEGER REFERENCES volume(id),
    purpose           TEXT    NOT NULL,
    provider          TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    input_tokens      INTEGER NOT NULL DEFAULT 0,
    output_tokens     INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens  INTEGER NOT NULL DEFAULT 0,
    cache_miss_tokens INTEGER NOT NULL DEFAULT 0,
    reasoning_tokens  INTEGER NOT NULL DEFAULT 0,
    cost_usd          REAL    NOT NULL DEFAULT 0,
    latency_ms        INTEGER NOT NULL DEFAULT 0,
    error             TEXT,
    created_at        TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX llm_call_volume_idx ON llm_call(volume_id);

CREATE TABLE event (
    id         INTEGER PRIMARY KEY,
    volume_id  INTEGER REFERENCES volume(id),
    kind       TEXT    NOT NULL,
    payload    TEXT    NOT NULL DEFAULT '{}',
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX event_volume_idx ON event(volume_id);

-- Series bible as validated JSON (pydantic model in yomiflow.bible); snapshots are frozen copies.
CREATE TABLE bible (
    series_id  INTEGER PRIMARY KEY REFERENCES series(id),
    data       TEXT    NOT NULL,
    updated_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE TABLE bible_snapshot (
    hash       TEXT    PRIMARY KEY,
    series_id  INTEGER NOT NULL REFERENCES series(id),
    data       TEXT    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

-- Phase 1 checkpoints: cast list and per-chapter map facts.
CREATE TABLE prescan_result (
    volume_id  INTEGER NOT NULL REFERENCES volume(id),
    stage      TEXT    NOT NULL,
    chapter_id INTEGER NOT NULL DEFAULT 0,
    data       TEXT    NOT NULL,
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (volume_id, stage, chapter_id)
);

-- Phase 2 checkpoint: the (clean, repaired) chat turn of each translated scene.
CREATE TABLE scene_turn (
    scene_id      INTEGER PRIMARY KEY REFERENCES scene(id),
    request       TEXT    NOT NULL,
    response      TEXT    NOT NULL,
    snapshot_hash TEXT    NOT NULL,
    model         TEXT    NOT NULL,
    created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE qa_issue (
    id         INTEGER PRIMARY KEY,
    volume_id  INTEGER NOT NULL REFERENCES volume(id),
    segment_id INTEGER REFERENCES segment(id),
    severity   TEXT    NOT NULL CHECK (severity IN ('error', 'warning', 'dev')),
    code       TEXT    NOT NULL,
    message    TEXT    NOT NULL,
    resolved   INTEGER NOT NULL DEFAULT 0 CHECK (resolved IN (0, 1)),
    created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX qa_issue_volume_idx ON qa_issue(volume_id);

CREATE TABLE job (
    id          INTEGER PRIMARY KEY,
    volume_id   INTEGER NOT NULL REFERENCES volume(id),
    kind        TEXT    NOT NULL,
    status      TEXT    NOT NULL DEFAULT 'running'
                CHECK (status IN ('running', 'done', 'failed', 'cancelled')),
    progress    REAL    NOT NULL DEFAULT 0,
    message     TEXT    NOT NULL DEFAULT '',
    started_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT
);
