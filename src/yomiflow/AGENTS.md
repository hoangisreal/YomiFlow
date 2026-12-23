# `src/yomiflow/` — the Python core

CLI and desktop app are two front ends over the same use cases: `cli/` and `web/` → `services/` / `pipeline.py` →
engines (`translate/`, `prescan/`, `qa/`, `align/`) → `store/`, `llm/`, `epub/`. Each package has its own
`AGENTS.md`; the modules at this level are below.

## Packages
- `epub/` `segment/` `formats/`: EPUB in and out, text blocks and placeholders, other input formats
- `prescan/` `bible/` `align/`: Phase 1, the series notebook, learning from a reference translation
- `translate/` `qa/`: Phase 2, refine, AI review, automatic checks
- `llm/` `secrets/`: providers, budget, API keys · `store/`: SQLite
- `services/` `cli/` `web/`: use cases, command line, local API

## Import and export rules (`project.py`)
- Export re-segments the source and matches stored segments by (document, index, hash).
- Hand edits are exported as typed (NFC only); machine lines go through `polish`. Note codes that v0.1.3 stored in a
  line are cut on export (`strip_note_codes`).
- English output must stay byte-identical when you work on Japanese (`lang == "ja"` branches, ADR-0018).
- Order inside `export_volume` (a bug usually belongs to one step): `_source_segments` (open → `clean_book` →
  `segment_book`) → per segment match, `strip_note_codes`, `polish`, `apply_translation` → footnotes →
  `_translate_toc` → `fix_fonts` → `set_language` → `make_horizontal` (ja) → bilingual copies →
  `apply_export_style` → identifier, title, series → `save` → `validate_epub` → optional epubcheck.

## Files
- `project.py`: `import_epub` → `_prepare` → `_store_volume`; `reimport_volume`, `_carry_phase1`, `_rebuild_turns`,
  `export_volume`, `_source_segments`, `_translate_toc`, `_joined_title`, `_epubcheck`, `find_replacements`,
  `apply_replacements`, `check_hand_edit`, `preview_apply`
- `source_lang.py`: `detect`, `normalize`, `kana_share`, `strip_ruby` (English or Japanese)
- `pipeline.py`: `run`, `plan` (cost question), `compare`, `queue_plan`, `paid_stages`, `STEPS`
  (prescan, translate, pronoun-fix, refine, qa). Not the same as `yomiflow run` (`cli/translation.py`)
- `config.py`: `Settings`, `RUN_KEYS`, `default_data_dir`, `config_dir`, `merge_app_settings`. A new `[run]` key
  joins `RUN_KEYS` and `Settings`, and `APP_RUN_KEYS` when the app may save it
- `estimate.py`: `estimate_volume`, `phase1_cost`, `phase2_cost` (calibrated from recorded calls; tests allow ±30%)
- `sidecar.py`: `main` (token on stdin, `READY <port>`), `create_app`, `TokenAuth`: the desktop app's process
- `errors.py`: `coded`, `code_of` (stable codes the app translates)
- `awake.py`: `keep_awake` · `filelock.py`: `held` (file lock) · `opener.py`: `open_link`, `open_folder`

Tests: `tests/pipeline/`, `tests/formats/`, `tests/contract/`. ADRs: 0001, 0011, 0012, 0018.
