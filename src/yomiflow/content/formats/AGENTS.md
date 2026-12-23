# `formats/` — every input becomes an EPUB before the normal pipeline (ADR-0002)

## Rules
- Detect the format by content, not by extension.
- Refusals are `FormatError` subclasses with a code (CLI exit 7).

## Files
- `__init__.py`: `ensure_epub`, `probe`, `_detect`
- `txt.py`: `decode`, `split_chapters`, `write_epub`, `txt_to_epub` (plain text → minimal EPUB 3)
- `calibre.py`: `find_ebook_convert`, `convert` (MOBI, AZW3, FB2, DOCX through Calibre)
- `errors.py`: `FormatError`, `EncodingError`, `UnsupportedFormatError`, `DrmError`

Tests: `tests/content/formats/`.
