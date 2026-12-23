# `epub/` — read, patch and write EPUB files

## Rules
- Edit the original DOM in place: keep CSS, illustrations, TOC and manifest. Never rebuild a book from text.
- Refusals are `EpubError` subclasses with a code (CLI exit 7).
- Export styles select `yf-*` classes, never bare tags.

## Files
- `book.py`: `EpubBook` (open, `document`, `unreadable`, `entry_name`, `toc`, `add_item`, `set_language`,
  `set_identifier`, `save`)
- `markup.py`: `parse_xml`, `balance_tags` (broken markup), `text_of` · `archive.py`: `check_zip`, `ZIP_ERRORS`
- `validate.py`: `validate_epub` (post-write check) · `errors.py`: `EpubError`
- `css.py`: `StyleResolver`, `clean_book` (span soup), `make_horizontal` (Japanese vertical books)
- `fonts.py`: `fix_fonts`, `missing_vietnamese` (embedded fonts that cannot render Vietnamese)
- `style.py`: `ExportStyle`, `apply_export_style`, `_mark_page`, `save_custom_font`, `_subset_font`
- `bilingual.py`: `pair_block`, `add_source_copies`, `drop_untranslated_runs`
- `footnotes.py`: `FootnoteWriter` (translator's notes)
- `cover.py`: `find_cover`, `read_cover`

Tests: `tests/formats/` (export, fonts, bilingual, notes, `formats/test_epub_style.py`). ADRs: 0001, 0007, 0019, 0022.
