# `align/` — learn from a Vietnamese translation the user already owns (ADR-0017)

## Rules
- A reference translation is only a file the user picks from disk: no URL, no download, the file is not kept.
- Model output is checked against the text before it counts (`_grounded`).
- Version constants: `LEARN_VERSION` (`lrn-v*`) and `LEARN_VERSION_JA`.

## Files
- `reader.py`: `read_reference`, `vietnamese_share` (EPUB or TXT → chapters of paragraphs)
- `aligner.py`: `align_chapters`, `align_paragraphs` (pure Python, no model)
- `store.py`: `build_alignment`, `load_alignment`, `MIN_ALIGNED_SHARE` (wrong-book refusal)
- `learn.py`: `learn_pairs`, `ask_batches`, `merge_learned`, `example_candidates`

Use case: `services/reference.py`. Tests: `tests/engines/align/`.
