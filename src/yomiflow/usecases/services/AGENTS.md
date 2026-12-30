# `services/` — use cases shared by the CLI and the API

## Rules
- CLI and API call the same functions here; logic goes here, not into a handler or a route.
- A use case that calls a model runs under `@_locked` (or `volume_lock`), takes its budget from `volume_budget`
  (counts what was spent, refuses archived volumes) and its runners from `make_runner` (writes `llm_call`).
  `probe_model` is the exception: no volume, its own small cap.
- After writing translations run `run_qa`, with `segment_ids` when few lines changed. A step that mends listed lines is
  also `@_checked_if_cut_short`, or the lines it mended before a Stop are paid for again.
- Refuse `:free` models (`_free_refused`). A fallback of the same family as the main model is dropped.
- A plan names every model a run may turn to: a new one the engine can fall back on joins `spare_models`.
- Stop is a `threading.Event` named `cancel`; `make_runner` takes it too, so that Stop ends a wait to retry.
  Off-peak waiting: `offpeak_gate`, or the engine's `offpeak_only`.
- Call through the package (`services.translate(…)`): no module has a use case's name. A test that fakes a function
  another use case calls patches the module that calls it.
- Neither the app's button nor the queue translates with a notebook that misses chapters.

## Files
- `__init__.py`: re-exports every use case
- `locks.py`: `volume_lock`, `series_locked` · `runners.py`: `volume_budget`, `make_runner`, `offpeak_gate`, `RetryNotice`
- `volumes.py`: `import_book`, `import_sample`, `reimport`, `library`, `volume_summary`, `estimate`, `remove_volume`
- `incoming.py`: `stage_book`, `import_incoming`, `sweep_incoming` (books waiting)
- `arrange.py`: `arrange_volumes` (undoable), `merge_plan`, `rename_series`,
  `order_series`
- `resets.py`: `reset`, `reset_preview` (back to untranslated; only here do hand edits go)
- `phase1.py`: `prescan`, `approve_bible` · `queues.py`: `run_series_queue`, `run_queue`, `queue_volumes`
  (per mode), `within_series_budget`
- `translation.py`: `translator`, `spare_models` (who gets refused or failed lines), `translate`, `start_over` (marks
  lines, calls no model), `unfinished_start_over`, `too_many_failed` (when failed lines stop a run), `fix_pronouns`,
  `retranslate_segments`, `redo_segments` (lock-free), `retranslate_for_bible`
- `routes.py`: `route_view`, `switch_route` (model of a running job)
- `review.py`: `refine`, `auto_review` (with bounded `redo_rounds`), `resolve_issues`, `auto_cycle_current` ·
  `cycle.py`: `CycleState` (where a review stopped) ·
  `compare.py`: `compare_models`
- `exports.py`: `export`, `export_current`, `save_export_copy`, `font_upload` (file name, style defaults, stale check)
- `monitor.py`: `job_history`, `job_calls`, `failed_lines`, `step_of`, `save_report` (for a public issue: only
  numbers, codes, listed phrases and places in the code; never free text)
- `notebook_changes.py`: `change_notebook` · `notebook.py`: `replace_bible`, `bible_view`, `import_termset` ·
  `notebook_share.py`: `share_notebook`, `preview_shared`, `merge_shared` ·
  `notebook_suggest.py`: `suggest_changes`, `proposal_view`
- `address.py`: `address_review`, `set_edge_relation`, `set_edge_words`
- `segments.py`: `edit_segment`, `apply_suggestion`, `apply_suggestions`, `undo_suggestions`, `dismiss_finding` (the AI review's findings), `unlock_segment` · `translator_notes.py`: `set_translator_notes`
- `quality.py`: `qa`, `issue_page`, `keep_phrase` · `rules.py`: `find_replace`, `add_rule`
- `suggestions.py`: `rule_suggestions` · `reference.py`: `add_reference`, `learn_from_reference`
- `connections.py`: `list_connection_views`, `upsert_custom_provider`
- `secret_store.py`: `use_secret_store`, `unlock_vault`, `setup_secret_backend`
- `app_settings.py`: `set_stage_models`, `set_budget`, `review_model` · `readiness.py`: `stage_readiness`, `require_ready`

Tests: `tests/usecases/`, `tests/interfaces/`, `tests/contract/test_coded_errors.py`. ADRs: 0012, 0013, 0020, 0021, 0028.
