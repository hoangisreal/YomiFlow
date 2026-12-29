# `translate/` — Phase 2: prompts, engine, refine, AI review

## Rules
- The model sees placeholder text only, and every answer passes `parse_output` + `check_line` before it is written;
  a one-line JSON reply goes through `parse_reply_text`, which cuts `⟦…⟧` codes.
- The bible is read-only here (`freeze` snapshots it per run).
- The prompt prefix stays byte-stable (provider cache, ADR-0005): a stored `scene_turn` is replayed exactly as sent.
- Machine text is written by `Translator._write` (polish → NFC → replacement rules → `write_machine_translation`).
- A changed prompt bumps its version constant; `translation_cache` keys and refine checkpoints contain it. Strategy
  changes start as an issue and are judged blind (`docs/ARCHITECTURE.md`, §6).
- Stop (`cancel`) finishes the scene at work; Ctrl-C (`_halt_calls`) sends no further request. Run threads through
  `_run_pool`, never treat `Cancelled` as a failed call or line, stop all chapters on `SAVE_ERRORS`.
- `retranslate_for_bible` flags lines `stale` first and records its scenes (event `bible.redo`).
- AI review never makes up a score: a failed audit leaves null scores, counted in `chapters_unscored`.

## Prompt versions (`prompt.py`: `prompt_version` picks one per series)
| Text changed | Bump |
|---|---|
| `STYLE_GUIDE`, `FORMAT_RULES`, chapter or scene request | `PLAIN_PROMPT_VERSION` and the three below |
| `TRANSLATOR_NOTES_RULES` / style examples / both | `NOTES_PROMPT_VERSION` / `EXAMPLES_PROMPT_VERSION` / `PROMPT_VERSION` |
| `COMPACT_FORMAT_RULES` | `COMPACT_SUFFIX` |
| `REFINE_GUIDE` / `self_review_request` | `REFINE_PROMPT_VERSION` / `REVIEW_VERSION` |
| `redo_request` / `pronoun_fix_system_prompt` | `REDO_VERSION` / none, its answers are not cached |
| resolve / consistency / audit / whole-read prompt | `RESOLVE_VERSION` / `CONSISTENCY_VERSION` / `AUDIT_VERSION` / `READ_VERSION` |
| a `*_JA` text only | its entry in `JA_VERSIONS` |

`tests/engines/prescan/test_japanese_pipeline.py` pins the hash of the main English prompts.

## Files
`Translator` is one class in six files; every part extends `RunBase`. A chapter runs `_run_chapters` → `_run_part` →
`_run_scenes` → `_translate_scene` → `_call_and_repair` → `_call_once` → `_accept` → `_write` / `_fail`
- `engine.py`: `Translator`: entry points `translate_volume`, `retranslate_scene`, `fix_pronouns`, `fix_lines`,
  `refine_volume`, `retranslate_for_bible`; `_run_chapters`, `_run_part`, `_run_scenes`
- `run_base.py`: `RunBase`: model route (`switch_route`), `_run_pool`, `_halt_calls`, `_accept`, `_write`, `_fail`
- `scene.py`: `SceneTranslator`: `_translate_scene`, `_call_and_repair`, `_call_once`, `_batches`,
  `_ask_pinned`, `_ask_rescuers`, `_accept_and_repair`
- `refine.py`: `SceneEditor`: `_refine_scene`, `_review_scene`, `_apply_edits` · `fix.py`: `LineFixer`
- `rescue.py`: `LineRescuer`: `_rescue`, `_rescue_lines` (lines still missing) ·
  `window.py`: `LineWindow`, `line_window` (a few lines with neighbours and pairs; also for `fix.py`)
- `state.py`: `RunStats`, `RouteEntry`, `Ctx` · `budget.py`: `estimate_output_tokens`, `group_parts`
- `answers.py`: `scene_answer`, `ScenesRead`, `merge_notes` · `carry.py`: `carry_reviews` (reimport)
- `prompt.py`: `system_prompt`, `chapter_message`, `scene_request`, `repair_request`, `pronoun_fix_request`
- `parse.py`: `parse_output`, `length_problem`, `refine_problem`, `polish`, `parse_reply_text` (one stored line:
  `lines.py`)
- `edits.py`: `edit_problem` (the gate) · `choices.py`: `undoable_batch` · `reviewer.py`: `resolve_open_issues`, `review_volume_consistency` · `audit.py`: `audit_volume_quality` · `reading.py`:
  `read_volume` (every line, errors by line), `still_open`
- `rules.py`: `apply_rules`, `apply_rules_to_volume`, `problem_of` · `regex_safety.py`: `is_unsafe`
- `suggest.py`: `suggest` (rules, terms from hand edits)
- `probe.py`: `probe` (a paid test line) · `dryrun.py`: `echo_reply` (offline provider answers)

Tests: `tests/engines/translate/`. ADRs: 0005, 0006, 0014, 0023.
