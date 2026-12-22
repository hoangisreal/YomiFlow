---
paths:
  - src/yomiflow/translate/**
---

# Phase 2: prompts, engine, refine, AI review

Rules
- The model sees placeholder text only, and every answer passes `parse_output` + `check_line` before it is written;
  a reply that carries one line in a JSON field goes through `parse_reply_text`, which cuts `⟦…⟧` codes.
- The bible is read-only here (`freeze` snapshots it per run); only Phase 1, learning and the user edit it.
- The prompt prefix must stay byte-stable (provider cache, ADR-0005): rendering is deterministic, and a stored
  `scene_turn` is replayed exactly as sent, never rewritten by a fix.
- Machine text is written by `Translator._write` (polish → NFC → replacement rules → `write_machine_translation`).
- A changed prompt bumps its version constant below; `translation_cache` keys and refine checkpoints contain it.
  Prompt strategy changes start as an issue and are judged blind (`docs/ARCHITECTURE.md`, §6).

- Stop (`cancel`) finishes the scene at work; Ctrl-C (`_halt_calls`) sends no further request. Run threads through
  `_run_pool`, catch neither `Cancelled` nor `CallsStoppedError` as a failed call, and stop all chapters on
  `_SAVE_ERRORS` (database, disk).
- `retranslate_for_bible` flags the lines `stale` first and records its scenes (event `bible.redo`): the same request
  after a stop pays only for the scenes left.
- AI review never makes up a score: a chapter whose audit call failed has null scores and counts in
  `chapters_unscored`.

Prompt versions (`translate/prompt.py`): `prompt_version` picks one per series
| Text changed | Bump |
|---|---|
| `STYLE_GUIDE`, `FORMAT_RULES`, chapter or scene request (every series) | `PLAIN_PROMPT_VERSION` (`p2-v*`) and the three below |
| `TRANSLATOR_NOTES_RULES` / style-example section / both on | `NOTES_PROMPT_VERSION` / `EXAMPLES_PROMPT_VERSION` / `PROMPT_VERSION` |
| `COMPACT_FORMAT_RULES` (opt-in) | `COMPACT_SUFFIX`, which `COMPACT_TAGS_PROMPT_VERSION` ends with |
| `REFINE_GUIDE` (editor) / `self_review_request` (session) | `REFINE_PROMPT_VERSION` (`ref-v*`) / `REVIEW_VERSION` (`rev-v*`) |
| `redo_request` / `pronoun_fix_system_prompt` | `REDO_VERSION` (`redo-v*`) / `PRONOUN_FIX_STANDALONE_VERSION` (`pf-s-v*`) |
| `resolve_system_prompt` / `consistency_system_prompt` / `audit_system_prompt` | `RESOLVE_VERSION` (`res-v*`) / `CONSISTENCY_VERSION` (`cons-v*`) / `AUDIT_VERSION` (`aud-v*`) |
| a `*_JA` text only | its entry in `JA_VERSIONS` |

`tests/pipeline/test_japanese_pipeline.py` pins the hash of the main English prompts; change it with the version.
Phase 1 and learn versions are in `notebook.md`.

Map (`src/yomiflow/`)
- `translate/engine.py`: `Translator`. Entry points `translate_volume`, `retranslate_scene`, `fix_pronouns`,
  `fix_lines`, `refine_volume`, `retranslate_for_bible`, `switch_route`. One call path: `_run_chapters` (threads) →
  `_run_part` (tiers 1 and 2) → `_run_scenes` (resume, replay) → `_translate_scene` (cache, turn) →
  `_call_and_repair` (batches, halving) → `_call_once` (fallback, repair rounds) → `_accept` → `_write` / `_fail`.
  Refine: `_review_volume` (session), `_refine_scene` (editor), `_apply_edits` (guards)
- `translate/prompt.py`: `system_prompt` (tier 1), `chapter_message` (tier 2), `scene_request` (tier 3),
  `repair_request`, `pronoun_fix_request`
- `translate/parse.py`: `parse_output`, `check_line`, `length_problem`, `refine_problem`, `polish`,
  `parse_translator_notes`, `parse_reply_text`, `leaked_codes`
- `translate/reviewer.py`: `resolve_open_issues`, `review_volume_consistency`, `audit_volume_quality`
- `translate/rules.py`: `apply_rules`, `apply_rules_to_volume`, `problem_of` (a stored rule that no longer runs) ·
  `translate/regex_safety.py`: `is_unsafe` (slow patterns)
- `translate/suggest.py`: `suggest` (rules and terms from repeated hand edits)

`pack_short_scenes_for_cache` is not called by the product. Tests: `tests/pipeline/` (`test_translate_*.py`,
prompt contracts, AI reviewer, rules).
