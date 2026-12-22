---
paths:
  - src/yomiflow/prescan/**
  - src/yomiflow/bible/**
  - src/yomiflow/align/**
---

# Phase 1, the series bible ("notebook"), address terms, reference translation

Rules
- The model states facts (`bond`, `age`, `tone`); the rule table picks the Vietnamese pair (ADR-0004). To change which
  words a pair gets, edit `bible/xungho.toml` (first match wins, special cases first), not a prompt.
- Reviewed entries win: `confirmed`/`pinned` entries and `terms_from` `user`/`reference` are never overwritten by a
  run; a disagreement becomes a proposal. Load → merge → save of a bible is one `transaction`.
- Model output is checked against the text before it counts: `verify_chapter_facts` (map quotes), `_grounded` (learn),
  `_check_reduced` (a reduce without characters is asked again, then `notebook_unusable`; never stored).
- `self_term`/`other_term` must pass `is_address_term`; names and honorifics belong in `call_name`.
- New optional `Bible` fields stay out of the JSON at their default (`canonical_json`): the digest keys scene turns.
- A use case that saves an edited bible calls `_note_changes` (`services/notebook.py`) in the same transaction: the event
  `bible.changed` keeps the offer to retranslate (`pending_characters`) until `bible.redone` (job done or dismissed).
- Version constants: `PROMPT_VERSION` (`p1-v*`, cast + map) and `PROMPT_VERSION_JA` key the checkpoints, so a bump
  makes users pay for a new map; `REDUCE_VERSION` (`red-v*`), `REDUCE_VERSION_COMPACT` and `REDUCE_VERSION_JA` cover
  reduce and edge fixes; `LEARN_VERSION` (`lrn-v*`) and `LEARN_VERSION_JA` cover learning.
- A reference translation is only a file the user picks from disk: no URL, no download, the file is not kept.

Map (`src/yomiflow/`)
- `prescan/phase1.py`: `run_prescan` → `_run`: cast → `map_one` per chapter (`_map_text`, `split_for_map`,
  `merge_facts`) → `_aggregate` → reduce → `fix_edges` → `reduced_to_bible` → merge. Prompts `CAST_SYSTEM`,
  `MAP_SYSTEM`, `REDUCE_SYSTEM`, `EDGE_FIX_SYSTEM`. Honorific cues `_CUES`, `honorific_facts`; mid-story changes
  `address_shifts`; Japanese cues `japanese_address_cues`
- `bible/model.py`: `Bible` (`effective_edge`, `present_characters`, `digest`), `Character`, `Edge`, `GlossaryEntry`;
  `merge_bibles`, `_same_person`, `established_edges`, `bible_problems`, `changed_characters`; rendering for the
  prompt `render_characters`, `render_glossary`, `render_edges`, `split_noun_bank`
- `bible/xungho.py`: `Relation`, `load_rules` (shipped table + the user's own file), `resolve`
- `bible/terms.py`: `ADDRESS_WORDS`, `is_address_term`
- `bible/match.py`: `TermMatcher` (many names in one pass)
- `bible/usage.py`: `usage`, `lines_with`, `nested_names`
- `bible/termsets.py`: `read_termset`, `merge_terms` (shared CSV sets)
- `bible/style_presets.py`: `BUILTIN`, `save_preset`
- `bible/io.py`: `load_bible`, `save_bible`, `freeze`
- `align/reader.py`: `read_reference`, `vietnamese_share`
- `align/aligner.py`: `align_chapters`, `align_paragraphs` (pure Python, no model)
- `align/store.py`: `build_alignment`, `load_alignment`, `MIN_ALIGNED_SHARE` (wrong-book refusal)
- `align/learn.py`: `ask_batches`, `merge_learned`, `example_candidates`

Use cases: review list, relation edits and style switches in `services/address.py`, approval in `services/phase1.py`,
saving and `dismiss_bible_changes` in `services/notebook.py`. The product always runs reduce with
`checkpoint_reduce`; `compact_reduce` is the CLI's opt-in `--compact-reduce`.

Tests: `tests/pipeline/test_prescan_phase1.py`, `tests/bible/`, `tests/align/`.
