-- 0004_volume_archive.sql: reimport keeps the replaced volume, archived.
-- translation_attempt is append-only and locked translations cannot be deleted, so a volume is
-- never re-segmented in place: reimport builds a new volume and archives the old one intact.
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
ALTER TABLE volume ADD COLUMN archived_at TEXT;
