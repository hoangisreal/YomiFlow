# `src/yomiflow/` — the Python core

Six layers, one folder each; imports only go down this list (ADR-0024, checked by `tests/contract/test_layers.py`).
Docs leave the layer out: `store/` is `infra/store/`.

## Layers
- `interfaces/`: `cli/`, `web/` and `sidecar.py`, front ends over the same use cases
- `usecases/`: `services/` (one module per area), the one-button pipeline, import and export, settings
- `engines/`: `prescan/` (Phase 1), `translate/` (Phase 2, refine, AI review), `qa/`, `align/` (reference translation)
- `content/`: `epub/`, `segment/`, `formats/`, and `bible/` (the series notebook)
- `infra/`: `store/` (SQLite), `llm/`, `secrets/`, `system/` (operating system)
- `shared/`: helpers without dependencies

## Import and export rules (`usecases/library/`)
- Export re-segments the source and matches stored segments by (document, index, hash).
- Hand edits are exported as typed (NFC only); machine lines go through `polish`. Note codes that v0.1.3 stored in a
  line are cut on export (`strip_note_codes`).
- English output must stay byte-identical when you work on Japanese (`lang == "ja"` branches, ADR-0018).
- Order inside `export_volume` (a bug usually belongs to one step): `_source_segments` (open → `clean_book` →
  `segment_book`) → per segment match, `strip_note_codes`, `polish`, `apply_translation` → footnotes →
  `translate_toc` → `fix_fonts` → `set_language` → `make_horizontal` (ja) → bilingual copies →
  `apply_export_style` → identifier, title, series → `save` → `validate_epub` → optional epubcheck.

## Files
- `usecases/library/importing.py`: `import_epub` → `prepare_import` → `store_volume`; `source_file`, `book_language`
- `usecases/library/reimport.py`: `reimport_volume`, `_carry_phase1`, `_rebuild_turns`
- `usecases/library/export.py`: `export_volume`, `_source_segments` · `usecases/library/toc.py`: `translate_toc`
- `usecases/library/replace.py`: `find_replacements`, `apply_replacements`
- `usecases/library/hand_edit.py`: `check_hand_edit`, `preview_apply` · `usecases/library/epubcheck.py`:
  `epubcheck_report`
- `shared/source_lang.py`: `detect`, `normalize`, `kana_share`, `strip_ruby` (English or Japanese)
- `usecases/pipeline.py`: `run`, `plan` (cost question), `compare`, `queue_plan`, `paid_stages`, `STEPS`
  (prescan, translate, pronoun-fix, refine, qa). Not the same as `yomiflow run` (`cli/translation.py`)
- `usecases/config.py`: `Settings`, `RUN_KEYS`, `merge_app_settings`. A new `[run]` key
  joins `RUN_KEYS` and `Settings`, and `APP_RUN_KEYS` when the app may save it
- `shared/paths.py`: `config_dir`, `default_data_dir`
- `engines/lines.py`: `check_line`, `leaked_codes`, `strip_note_codes`, `parse_notes`, `parse_translator_notes`,
  `translator_note_of` (one stored line, shared by `translate/` and `qa/`)
- `usecases/estimate.py`: `estimate_volume`, `phase1_cost`, `phase2_cost` (calibrated from recorded calls;
  tests allow ±30%)
- `interfaces/sidecar.py`: `main` (token on stdin, `READY <port>`), `create_app`: the desktop app's process
- `shared/errors.py`: `coded`, `code_of` (stable codes the app translates)
- `infra/system/awake.py`: `keep_awake` · `infra/system/filelock.py`: `held` (file lock)
- `infra/system/opener.py`: `open_link`, `open_folder`

Tests: `tests/pipeline/`, `tests/formats/`, `tests/contract/`. ADRs: 0001, 0011, 0012, 0018, 0024.
