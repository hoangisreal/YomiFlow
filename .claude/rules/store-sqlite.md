---
paths:
  - src/yomiflow/store/**
  - "**/*.sql"
---

# SQLite store (`<data>/yomiflow.db`)

Rules
- stdlib `sqlite3`; every value is a `?`/`:name` parameter, never f-string SQL.
- Writes happen inside `transaction(conn)` (`BEGIN IMMEDIATE`). Machine text has one write path,
  `write_machine_translation`; the lock is guarded there, in its SQL condition and by a trigger.
- `translation_attempt` is append-only; archive a volume instead of deleting.
- `store/repo.py` returns pydantic models, never `sqlite3.Row`; errors are the classes in `store/errors.py`.
- Each thread opens its own connection (`open_db`). A full disk is one coded error: `is_disk_full`, `disk_full_named`
  (`store/errors.py`).
- Before a new table or column, check whether an `event` row does (settings of a volume, reports, checkpoints do).

Add a column
1. New `store/migrations/NNNN_<slug>.sql`, next number, no gap, no `BEGIN`/`COMMIT`/`PRAGMA user_version` in it; never
   edit a committed one. `migrate` backs the database up first.
2. `store/repo.py`: the `…Row` model, its select constant (`_VOLUME_SELECT`, `_SEGMENT_SELECT`, `_TRANSLATION_SELECT`,
   `_JOB_SELECT`, `_RULE_SELECT`), the insert or update.
3. Must it survive a reimport? `carry_translation`, `carry_dismissals`, `carry_prescan`, `move_costs`;
   events are not copied unless `_carry_phase1` (`project.py`) does it.
4. Tests that know the schema: the version in `tests/store/test_store.py`, the start versions in
   `tests/store/test_migrations.py`, the downgrade in `tests/store/test_backup.py`. A row model used by the API
   changes the OpenAPI snapshot too (`web-api.md`).

Tables
- Book: `series` `volume` `chapter` `scene` `segment` `utterance`
- Text: `translation` (current; `origin` llm/fallback/cache/human/override, `human_locked`, `flag` stale/fallback,
  `notes`, `raw_text` before replacement rules) · `translation_attempt` (history, refused ones `valid = 0`) ·
  `human_override` (hand edits by `source_hash`, series-wide) · `translation_cache` · `scene_turn` (request and answer
  as sent)
- Notebook: `bible` `bible_snapshot` (JSON) · `prescan_result` (cast/map checkpoints)
- Quality: `qa_issue` · `qa_rule_off` · `replace_rule`
- Runs: `job` · `llm_call` (tokens, USD, latency by `purpose` such as `translate.scene`) · `event` (kinds such as
  `prescan.done`, `coverage`, `bible.approved`, `bible.changed`, `bible.redone`, `bible.redo`, `source.lang`, `refine.scene`, `review.audit`, `compare.run`, `job.stop`, `export`) ·
  `batch_job` (unused so far)

Map (`src/yomiflow/`)
- `store/db.py`: `connect`, `open_db`, `transaction`, `migrate`, `backup_db`
- `store/repo.py`, in file order: volumes `create_volume`, `require_active`, `archive_volume` · structure
  `list_segments`, `list_utterances` · translations `get_translations`, `write_machine_translation`,
  `set_human_translation`, `unlock_translation`, `flag_stale`, `apply_overrides` · dry run `discard_dry_run` · cache
  `cache_key` · costs `record_llm_call`, `call_groups` · events `add_event`, `latest_event` · bible
  `load_bible_json`, `bible_approved` · turns `put_scene_turn` · issues `replace_qa_issues`, `list_qa_issues`,
  `resolve_qa_issue` · jobs `start_job`, `update_job` · rules `insert_rule`

Tests: `tests/store/`; use `tmp_path` and call `settings.ensure_dirs()` before `connect(settings.db_path)`.
