# ADR-0002: Every input format becomes an EPUB before the pipeline

**Status:** accepted (2026-12-10)

## Context
Users also own TXT, MOBI, AZW3, FB2 and DOCX files. Supporting each format end to end would multiply the
pipeline; the EPUB path (ADR-0001) is already well tested.

## Decision
- `formats/` detects the format by content, not extension: a zip with an EPUB `mimetype` → EPUB;
  MOBI/AZW3/DOCX/FB2 → Calibre's `ebook-convert` if installed; anything else is tried as TXT. Every path ends
  as an EPUB that enters the existing pipeline.
- TXT encoding: BOM → strict UTF-8 → `charset-normalizer`. Never `errors="replace"`; low confidence raises a
  typed error and the user picks `--encoding`.
- TXT chapters: a short standalone line between blank lines that matches a heading pattern (`Chapter N`,
  `Prologue`/`Epilogue`/`Interlude`/`Afterword`, `第…章`, `プロローグ`…) with increasing numbers, compared as volume,
  chapter, decimal (`Volume 2 Chapter 1.5`). `Part 1…3` under every chapter stay lines of it. A line that
  reads on like a sentence (`Chapter 3 was her favourite.`) is a heading only when no plain heading has its number
  and one next to it exists: some books write every title that way. Scene breaks
  (`* * *`, `＊＊＊`, `◇◇◇`) become `<hr/>`.
- The generated EPUB is deterministic (fixed timestamps, uid from the content hash) so duplicate imports are
  still caught by sha256.
- Calibre runs as an external process (argument array, time limit, never bundled). DRM is refused with an
  explanation; KFX is not supported.

## Consequences
No new EPUB-writing dependency; Calibre stays optional.
