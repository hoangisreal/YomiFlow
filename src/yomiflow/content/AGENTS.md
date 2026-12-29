# `content/` — books: input formats, EPUB in and out, segments

The series notebook has its own guide, `bible/`.

## Rules
- Every input becomes an EPUB first (ADR-0002). Detect the format by content, not by extension.
- Edit the original DOM in place: keep CSS, illustrations, TOC and manifest. Never rebuild a book from text.
- The model never sees raw XHTML. Text goes back only through `apply_translation`, which validates every
  placeholder (all present, once, well nested) before touching the DOM.
- Changing what cleanup + segmentation produce bumps `PIPELINE_VERSION` (its comment is the version history) and the
  fingerprint in `tests/content/segment/test_segment.py`: export matches stored segments by (document, index, hash),
  so a silent change loses translations.
- The rules before `LINE_CUTS_VERSION` and `LOOSE_BLOCKS_VERSION` still exist (`line_cuts=False`,
  `loose_blocks=False`): export of an older volume uses whichever matches better, so never drop those branches.
- Refusals are `EpubError` or `FormatError` subclasses with a code (CLI exit 7).
- Export styles select `yf-*` classes, never bare tags.

## Files
Input formats
- `formats/__init__.py`: `ensure_epub`, `probe`, `_detect`
- `formats/txt.py`: `decode`, `split_chapters`, `write_epub`, `txt_to_epub`
- `formats/calibre.py`: `find_ebook_convert`, `convert` (MOBI, AZW3, FB2, DOCX)
- `formats/errors.py`: `FormatError`, `EncodingError`, `UnsupportedFormatError`, `DrmError`

EPUB
- `epub/book.py`: `EpubBook` (open, `document`, `toc`, `add_item`, `set_language`, `set_identifier`, `save`)
- `epub/markup.py`: `parse_xml`, `balance_tags`, `text_of` · `epub/archive.py`: `check_zip`, `ZIP_ERRORS`
- `epub/validate.py`: `check_epub` (every write), `validate_epub` · `epub/errors.py`: `EpubError`
- `epub/css.py`: `StyleResolver`, `clean_book` (span soup), `make_horizontal` (Japanese vertical books)
- `epub/fonts.py`: `fix_fonts`, `missing_vietnamese`
- `epub/style.py`: `ExportStyle`, `apply_export_style`, `_mark_page`, `save_custom_font`, `_subset_font`
- `epub/bilingual.py`: `SourceCopies`, `pair_block`, `add_source_copies`, `drop_untranslated_runs`
- `epub/footnotes.py`: `FootnoteWriter` (translator's notes) · `epub/cover.py`: `find_cover`, `read_cover`

Segments
- `segment/structure.py`: `segment_book` → `segment_document` (blocks, `_is_break` scene breaks, `_split_long`,
  `_cut_at_line_breaks`, `_giant_holders`), `split_utterances`, `_chapter_title`, `split_parts`, `coverage_gaps`
  (text no segment covers; total 0 = file missing), `vietnamese_marks`, `source_hash`, `estimate_tokens`
- `segment/placeholder.py`: `build_skeleton` (DOM → `<tN>` text), `validate`, `mend`,
  `apply_translation`, `ruby_text`

Tests: `tests/content/`, `tests/usecases/test_reimport.py`. ADRs: 0001, 0002, 0007, 0018, 0019, 0022.
