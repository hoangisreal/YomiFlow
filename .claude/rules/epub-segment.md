---
paths:
  - src/yomiflow/epub/**
  - src/yomiflow/segment/**
  - src/yomiflow/formats/**
  - src/yomiflow/project.py
  - src/yomiflow/source_lang.py
---

# Import, segmentation, export

Rules
- Edit the original DOM in place: keep CSS, illustrations, TOC and manifest. Text goes back only through
  `apply_translation`, which validates every placeholder (all present, once, well nested) before touching the DOM.
- Changing what cleanup + segmentation produce bumps `PIPELINE_VERSION` (`segment/structure.py`, its comment is the
  version history) and the fingerprint in `tests/segment/test_segment.py`: export matches stored segments by
  (document, index, hash), so a silent change loses translations.
- English output must stay byte-identical when you work on Japanese (`lang == "ja"` branches, ADR-0018).
- Refusals are `EpubError` / `FormatError` subclasses with a code (CLI exit 7).

Map (`src/yomiflow/`)
- `project.py`: `import_epub` → `_prepare` (copy, clean, detect language, segment) → `_store_volume`;
  `reimport_volume` (new volume, old one archived, `_carry_phase1`, `_rebuild_turns`); `export_volume`,
  `_translate_toc`, `_epubcheck`; `find_replacements` / `apply_replacements`; `preview_apply`
- `segment/structure.py`: `segment_book` → `segment_document` (blocks, `_is_break` scene breaks, `_split_long`),
  `split_utterances`, `_chapter_title`, `split_parts`, `coverage_gaps` (text no segment covers),
  `vietnamese_marks`
- `segment/placeholder.py`: `build_skeleton` (DOM → `<tN>` text), `validate`, `apply_translation`, `ruby_text`
- `epub/book.py`: `EpubBook` (open, `document`, `toc`, `add_item`, `set_language`, `set_identifier`, `save`),
  `parse_xml` / `balance_tags` (broken markup), `validate_epub` (post-write check)
- `epub/css.py`: `StyleResolver`, `clean_book` (span soup), `make_horizontal` (Japanese)
- `epub/fonts.py`: `fix_fonts`, `missing_vietnamese`
- `epub/style.py`: `ExportStyle`, `apply_export_style`, `save_custom_font`, `_subset_font`
- `epub/bilingual.py`: `pair_block`, `add_source_copies`, `drop_untranslated_runs`
- `epub/footnotes.py`: `FootnoteWriter` (translator's notes)
- `epub/cover.py`: `find_cover`, `read_cover`
- `formats/__init__.py`: `ensure_epub`, `probe`, `_detect` (by content, not extension)
- `formats/txt.py`: `decode`, `split_chapters`, `write_epub`
- `formats/calibre.py`: `find_ebook_convert`, `convert`
- `source_lang.py`: `detect`, `strip_ruby`

Order inside `export_volume` (a bug usually belongs to one step): open → `clean_book` → `segment_book` → per
segment match and `apply_translation(polish(…))` → footnotes → `_translate_toc` → `fix_fonts` → `set_language` →
`make_horizontal` (ja) → bilingual copies → `apply_export_style` → identifier, title, series → `save` →
`validate_epub` → optional epubcheck. `services.export` wraps it: file name, style defaults, stale check.

Tests: `tests/formats/` (export, fonts, bilingual, notes, TXT), `tests/segment/`, `tests/pipeline/test_reimport.py`,
`tests/formats/test_epub_style.py`.
