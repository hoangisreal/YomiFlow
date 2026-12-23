# `prescan/` — Phase 1: read a volume, build the series notebook

The notebook model is `bible/`; learning from a reference translation is `align/`.

## Rules
- The model states facts (`bond`, `age`, `tone`); the rule table picks the Vietnamese pair (ADR-0004).
- Model output is checked against the text before it counts: `verify_chapter_facts` (map quotes), `check_reduced`
  (a reduce without characters is asked again, then `notebook_unusable`; never stored).
- Version constants: `PROMPT_VERSION` (`p1-v*`, cast + map) and `PROMPT_VERSION_JA` key the checkpoints, so a bump
  makes users pay for a new map; `REDUCE_VERSION`, `REDUCE_VERSION_COMPACT` and `REDUCE_VERSION_JA` cover reduce and
  edge fixes.
- The product always reduces with `checkpoint_reduce`; `compact_reduce` is the CLI's opt-in `--compact-reduce`.

## Files
- `phase1.py`: `run_prescan` → `_run`: cast → `map_one` per chapter → gather → reduce → fix pairs → merge
- `prompts.py`: `CAST_SYSTEM`, `MAP_SYSTEM`, `REDUCE_SYSTEM`, `EDGE_FIX_SYSTEM`, the Japanese variants, versions
- `schema.py`: what the model answers (`CastList`, `ChapterFacts`, `Reduced`)
- `chapter_map.py`: `map_text`, `split_for_map`, `merge_facts`, `verify_chapter_facts`
- `reduce.py`: `aggregate`, `check_reduced`, `reduced_to_bible` · `edges.py`: `fix_edges`, `inherit_pair_facts`
- `cues.py`: honorific cues `_CUES`, `honorific_facts`; mid-story changes `address_shifts`; Japanese cues
  `japanese_address_cues`

Use cases: `services/phase1.py`. Tests: `tests/engines/prescan/test_prescan_phase1.py`. ADRs: 0003, 0004.
