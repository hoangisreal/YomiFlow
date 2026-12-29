# `store/` — SQLite state (`<data>/yomiflow.db`)

## Rules
- stdlib `sqlite3`; every value is a `?`/`:name` parameter, never f-string SQL.
- Writes happen inside `transaction` (`BEGIN IMMEDIATE`). Machine text has one write path,
  `write_machine_translation`; the hand-edit lock is guarded there, in its SQL condition and by a trigger.
  `remove_hand_edits`, `take_back_hand_edit` unlock (ADR-0007).
- `translation_attempt` is append-only; archive a volume instead of deleting.
- `repo/` returns pydantic models, never `sqlite3.Row`; errors are the classes in `errors.py`.
- Each thread opens its own connection (`open_db`). A full disk is one coded error: `is_disk_full`, `disk_full_named`.
- Before a new table or column, check whether an `event` row does (volume settings, reports, checkpoints do).

## Add a column
1. New `migrations/NNNN_<slug>.sql`, next number, no `BEGIN`/`COMMIT`/`PRAGMA user_version`; never edit a committed
   one. `migrate` backs the database up first.
2. `repo/rows.py`: the `…Row` model; in the module of its area: the `_…_SELECT` constant, the insert or update.
3. Survive a reimport? `carry_translation`, `carry_dismissals`, `carry_prescan`, `move_costs`; events by
   `_carry_phase1` (`usecases/library/reimport.py`), `carry_reviews` (`engines/translate/carry.py`).
4. Update `tests/infra/store/` (schema version, start versions, downgrade) and, for an API row model, the OpenAPI snapshot.

## Tables
- Book: `series` `volume` `chapter` `scene` `segment` `utterance`
- Text: `translation` (current; `origin`, `human_locked`, `flag`, `notes`, `raw_text`) · `translation_attempt`
  (history) · `human_override` (hand edits by `source_hash`, series-wide) · `translation_cache` · `scene_turn`
- Notebook: `bible` `bible_snapshot` (JSON) · `prescan_result` (cast/map checkpoints)
- Quality: `qa_issue` · `qa_rule_off` · `replace_rule`
- Runs: `job` · `job_log` (progress, bounded) · `llm_call` (tokens, USD, latency, error by
  `purpose`, chapter and scene) · `bad_reply` (unusable replies, bounded; book text) ·
  `event` (kinds such as `prescan.done`, `bible.approved`, `bible.redo`, `refine.scene`, `job.stop`, `export`) ·
  `batch_job` (unused)

## Files
- `db.py`: `connect`, `open_db`, `transaction`, `migrate`, `backup_db`
- `errors.py`: `StoreError`, `NotFoundError`, `HumanLockedError`, `DiskFullError`, `is_disk_full`, `disk_full_named`
`repo/`: callers write `repo.get_volume(…)`; a new public name joins `repo/__init__.py`
- `repo/rows.py`: every `…Row` model, `one_row`, `id_marks`, `nfc`
- `repo/volumes.py`: `create_volume`, `require_active`, `archive_volume`, `get_or_create_series`, `place_volumes`
- `repo/segments.py`: `list_segments`, `list_utterances`, `list_scenes`, `list_active_chapters`
- `repo/translations.py`: `write_machine_translation`, `set_human_translation`, `take_back_hand_edit`, `unlock_translation`, `flag_stale`,
  `flag_restart`, `settled`, `editable`, `carry_translation`, `apply_overrides`, `remove_hand_edits`, `discard_dry_run`, `last_change`,
  `failed_tries`, `last_failures` (why a line has no translation)
- `repo/runs.py`: `cache_key`, `put_scene_turn`, `put_prescan`, `carry_prescan`
- `repo/calls.py`: `record_llm_call`, `add_bad_reply`, `list_bad_replies`, `calls_of_job`,
  `volume_cost`, `totals_by_purpose`, `move_costs`
- `repo/events.py`: `add_event`, `replace_event`, `latest_event`, `export_to`, `last_departure` (a volume that left a series),
  `number_taken_since`, `renumberings_to` (what an undo looks up), `event_since` (not from before a reset)
- `repo/rules.py`: `insert_rule`
- `repo/bible.py`: `load_bible_json`, `bible_approved`, `note_bible_change`, `pending_bible_changes`,
  `job_holds_old_notebook`
- `repo/issues.py`: `replace_qa_issues`, `list_qa_issues`, `resolve_qa_issue`, `carry_dismissals`
- `repo/jobs.py`: `start_job`, `update_job`, `fail_stale_job`, `request_stop`, `job_page`, `list_job_log`

Tests: `tests/infra/store/` (`settings.ensure_dirs()` before `connect`). ADRs: 0001, 0007.
