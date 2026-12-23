-- 0002_pipeline_version.sql: stamp each volume with the segmentation pipeline that imported it.
-- Export re-segments the source and matches by hash, so a newer pipeline can silently skip
-- translations; 0 marks volumes imported before stamping existed.
-- The runner wraps this file in BEGIN/COMMIT and bumps user_version; do not add those here.
ALTER TABLE volume ADD COLUMN pipeline_version INTEGER NOT NULL DEFAULT 0;
