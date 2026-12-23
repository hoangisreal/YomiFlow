# `segment/` — text blocks, placeholders, scenes

## Rules
- The model never sees raw XHTML. Text goes back only through `apply_translation`, which validates every
  placeholder (all present, once, well nested) before touching the DOM.
- Changing what cleanup + segmentation produce bumps `PIPELINE_VERSION` (`structure.py`, its comment is the version
  history) and the fingerprint in `tests/content/segment/test_segment.py`: export matches stored segments by
  (document, index, hash), so a silent change loses translations.
- The rules before `LINE_CUTS_VERSION` and `LOOSE_BLOCKS_VERSION` still exist (`line_cuts=False`,
  `loose_blocks=False`): export of an older volume uses whichever matches better, so never drop those branches.

## Files
- `structure.py`: `segment_book` → `segment_document` (blocks, `_is_break` scene breaks, `_split_long`,
  `_cut_at_line_breaks`, `_giant_holders`), `split_utterances`, `_chapter_title`, `split_parts`, `coverage_gaps`
  (text no segment covers; total 0 = file missing), `vietnamese_marks`, `source_hash`, `estimate_tokens`
- `placeholder.py`: `build_skeleton` (DOM → `<tN>` text), `validate`, `apply_translation`, `ruby_text`

Tests: `tests/content/segment/`, `tests/usecases/test_reimport.py`. ADRs: 0001, 0018.
