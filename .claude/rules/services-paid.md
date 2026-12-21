---
paths:
  - src/yomiflow/services.py
  - src/yomiflow/pipeline.py
  - src/yomiflow/cli.py
  - src/yomiflow/estimate.py
---

# Paid use cases

- Use cases that call an LLM (`prescan`, `translate`, `refine`, `fix_pronouns`, `retranslate_*`, `reimport`,
  `auto_review`, `resolve_issues`, `reference_learn`, the pipeline) run under `@_locked` or
  `with volume_lock(settings, volume_id)` (file lock `<data_dir>/locks/volume-<id>.lock`).
- The budget always comes from `volume_budget(conn, settings, volume_id)` (adds what was already spent, refuses
  archived volumes); runners come from `make_runner` so every call is recorded in `llm_call`.
- Refuse `:free` models for Phase 2/refine with `ProviderError`; a fallback model must be from another family
  (`model_family`).
- After writing translations run `run_qa` (pass `segment_ids` when only a few segments changed).
- Off-peak waiting goes through `offpeak_gate`; cancellation through a `threading.Event` named `cancel`.
- CLI exit codes and `--json` shapes are a public contract (`docs/agents/SKILL.md`): add fields, never rename.
- Constants in `estimate.py` are calibrated from measured `llm_call` rows; tests allow ±30%.
