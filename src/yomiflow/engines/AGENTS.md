# `engines/` — `prescan/` (Phase 1) and `align/` (reference translation)

`translate/` and `qa/` have their own guides. The notebook model is `bible/`.

## Rules
- Model output is checked against the text before it counts: `verify_chapter_facts` (map quotes), `check_reduced`
  (a reduce without characters is asked again, then `notebook_unusable`; never stored), `_grounded` (learning).
- The model states facts (`bond`, `age`, `tone`); the rule table picks the Vietnamese pair (ADR-0004).
- Prompt versions: `PROMPT_VERSION` (`p1-v*`, cast + map) and `PROMPT_VERSION_JA` key the checkpoints, so a bump makes
  users pay for a new map; `REDUCE_VERSION`, `REDUCE_VERSION_COMPACT` and `REDUCE_VERSION_JA` cover reduce and edge
  fixes; `LEARN_VERSION` (`lrn-v*`) and `LEARN_VERSION_JA` cover learning; `SUGGEST_VERSION` (`sug-v*`) covers changes on request.
- The product always reduces with `checkpoint_reduce`; `compact_reduce` is the CLI's opt-in `--compact-reduce`.
- A reference translation is only a file the user picks from disk: no URL, no download, the file is not kept.
- Many calls at once go through `run_pool`, never a pool of your own: it is what makes Ctrl-C end the waits, send
  nothing more and still wait for the replies on their way, for the work to save. Its `halt` must end every wait inside the work.

## Files
- `pool.py`: `run_pool` (shared by `translate/`, `prescan/` and `align/`)
- `lines.py`: `check_line`, `mend_line`, `lost_text`, `leaked_codes`, `strip_note_codes`, `parse_notes`, `parse_translator_notes`,
  `translator_note_of` (one stored line, shared by `translate/` and `qa/`)

Phase 1
- `prescan/phase1.py`: `run_prescan` → `_ReadAhead`: its `run` names the steps: `_cast` → `_map_chapters` → `_reduce` → `_fix_pairs` → `_merge`
- `prescan/prompts.py`: `CAST_SYSTEM`, `MAP_SYSTEM`, `REDUCE_SYSTEM`, `EDGE_FIX_SYSTEM`, Japanese variants, versions, `prompts_for`
- `prescan/schema.py`: what the model answers (`CastList`, `ChapterFacts`, `Reduced`)
- `prescan/chapter_map.py`: `map_text`, `OutputRoom`, `split_for_map`, `merge_facts`, `verify_chapter_facts`
- `prescan/reduce.py`: `aggregate`, `check_reduced`, `reduced_to_bible`, `drop_self_words`
- `prescan/edges.py`: `fix_edges`, `inherit_pair_facts`
- `prescan/cues.py`: honorific cues `_CUES`, `honorific_facts`; mid-story changes `address_shifts`; Japanese cues
  `japanese_address_cues`
- `prescan/suggest.py`: `ask_changes`, `suggest_prompt` (changes to the notebook on request)

Reference translation
- `align/reader.py`: `read_reference`, `vietnamese_share` (EPUB or TXT → chapters of paragraphs)
- `align/aligner.py`: `align_chapters`, `align_paragraphs` (pure Python, no model)
- `align/store.py`: `build_alignment`, `load_alignment`, `MIN_ALIGNED_SHARE` (wrong-book refusal)
- `align/learn.py`: `learn_pairs`, `ask_batches`, `merge_learned`, `example_candidates`

Use cases: `services/phase1.py`, `services/reference.py`. Tests: `tests/engines/`. ADRs: 0003, 0004, 0017.
