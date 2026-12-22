---
paths:
  - src/yomiflow/services/**
  - src/yomiflow/pipeline.py
  - src/yomiflow/cli/**
  - src/yomiflow/config.py
  - src/yomiflow/estimate.py
---

# Use cases, pipeline, CLI, settings

Rules
- CLI and API call the same functions in `services/`; logic goes there, not into a handler or a route.
- A use case that calls a model runs under `@_locked` (or `with volume_lock(…)`), takes its budget from
  `volume_budget` (counts what was spent, refuses archived volumes) and its runners from `make_runner` (writes
  `llm_call`). `probe_model` is the exception: no volume, its own small cap.
- After writing translations run `run_qa`, with `segment_ids` when few lines changed.
- Refuse `:free` models (`_free_refused`). A fallback of the same family as the main model is dropped.
- Stop is a `threading.Event` named `cancel`; Ctrl-C on the CLI also calls `LLMRunner.stop_calls`. Off-peak waiting: `offpeak_gate` for Phase 1 and learning, the engine's
  `offpeak_only` for Phase 2.
- Exit codes and `--json` shapes are a public contract (`docs/agents/SKILL.md`): add fields, never rename. A new paid
  command also joins `PAID_COMMANDS` and that file; `_confirm_spend` then asks for it at a terminal (`run` asks by
  itself, after the import).
- `estimate.py` constants are calibrated from `llm_call` rows; tests allow ±30%.

Recipes
- New CLI command: `build_parser`, a `_name` handler in its area's `cli/` module, `_COMMANDS`, a line in SKILL.md.
- New `[run]` key: `RUN_KEYS` and a `Settings` field; also `APP_RUN_KEYS` when the app may save it.

Map (`src/yomiflow/`)
- `services/` re-exports every use case: call `services.translate(…)`. No module has a use case's name. A test that
  fakes a function another use case calls patches the module that calls it.
- `services/locks.py`: `volume_lock` · `services/runners.py`: `volume_budget`, `make_runner`, `RetryNotice`
- `services/connections.py`: `list_connection_views` · `services/secret_store.py`: `unlock_vault` ·
  `services/chatgpt.py`: `start_chatgpt_sign_in` · `services/app_settings.py`: `set_stage_models`, `set_budget` ·
  `services/readiness.py`: `stage_readiness`
- `services/volumes.py`: `import_book`, `reimport`, `library`, `volume_summary` · `services/phase1.py`: `prescan`,
  `approve_bible` · `services/queues.py`: `run_series_queue`
- `services/translation.py`: `translator`, `translate`, `fix_pronouns`, `retranslate_segments`, `retranslate_for_bible` ·
  `services/routes.py`: `switch_route` · `services/review.py`: `refine`, `auto_review`, `resolve_issues` ·
  `services/compare.py`: `compare_models` · `services/exports.py`: `export`, `save_export_copy`
- `services/notebook.py`: `replace_bible`, `import_termset` · `services/address.py`: `address_review` ·
  `services/segments.py`: `edit_segment` · `services/translator_notes.py`: `set_translator_notes` ·
  `services/quality.py`: `issue_page`, `keep_phrase` · `services/rules.py`: `find_replace`, `add_rule` ·
  `services/suggestions.py`: `rule_suggestions` · `services/reference.py`: `learn_from_reference`
- `pipeline.py`: `run` (`STEPS`: prescan, translate, pronoun-fix, refine, qa), `plan` (cost question), `compare`,
  `queue_plan`, `paid_stages`
- `cli/app.py`: `main`, `_dispatch` (error → exit code), `_COMMANDS` · `cli/parser.py`: `build_parser` ·
  `cli/spending.py`: `PAID_COMMANDS`, `_confirm_spend`, `_spends` · `cli/output.py`: `exit_code_for`, `_JsonOut`
- `config.py`: `Settings`, `RUN_KEYS`, `default_data_dir`, `config_dir`, `merge_app_settings` (what the app may set)
- `estimate.py`: `estimate_volume`, `phase1_cost`, `phase2_cost`

Not the same thing: `pipeline.run` (the app's one button, five steps) and `yomiflow run` (`_run` in `cli/translation.py`: import,
prescan, translate, export); a queue only does Phase 1 and Phase 2. Neither the app's button nor the queue translates
with a notebook that misses chapters (`prescan_map_failures` → `prescan_failed`).

Tests: `tests/cli/`, `tests/pipeline/`, `tests/contract/test_coded_errors.py`.
