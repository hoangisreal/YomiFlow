# ADR-0022: EPUB export styling and embedded Vietnamese fonts

**Status:** accepted (2026-12-21; styling by marked elements 2026-12-22)

## Context
Readers export Vietnamese EPUBs for e-ink and mobile apps (KOReader, Kobo, Kindle, Apple Books,
Moon+ Reader, Foliate). Previously export only stripped body fonts missing Vietnamese diacritics
(`epub/fonts.py`) and optionally added bilingual English source copies (`epub/bilingual.py`).
Readers wanted to pick a Vietnamese-ready font (built-in or uploaded from disk) and adjust basic
reading typography (size, line height, alignment, paragraph indent/gap, page margins) without
rebuilding the book.

## Decision
- **Still in-place on the original DOM (ADR-0001).** All styling lives in a single added
  stylesheet `yomiflow-style.css` (linked last in `<head>` of every spine document) and optional
  embedded font files under `Fonts/yf-<slug>-<face>.<ext>`.
- **EPUB 3.0 Core Media Types for built-in fonts.** Built-in presets ship as full 4-face TTF
  families (Regular, Italic, Bold, BoldItalic) under SIL OFL 1.1 (`Liberation Serif`, `Open Sans`)
  in `src/yomiflow/content/epub/bundled_fonts/`, because Kobo and Apple Books do not reliably synthesize
  bold/italic from a single font file and older readers do not support WOFF2.
- **Custom user fonts live in `<data_dir>/fonts/<font_id>/`.** Users can upload `.ttf`, `.otf`,
  `.woff`, or `.woff2` files. Every upload is parsed with `fontTools` and checked with
  `missing_vietnamese()`; missing diacritics are reported as warnings rather than silently broken.
  Uploaded fonts are grouped by family metadata (`name` / `OS/2` tables) so adding Regular + Italic
  + Bold attaches faces cleanly under one selectable family.
- **Automatic subsetting via `fontTools.subset`.** Enabled by default (`subset_fonts=True`),
  keeping all Vietnamese letters (`VI_CHARS`), printable ASCII, common Vietnamese/book punctuation,
  and every character present in the book's text documents, reducing embedded font size by ~70–85%
  while retaining layout tables (`kern`, `GPOS`, `GSUB`). Falls back cleanly to the original bytes
  if subsetting fails on an unusual font.
- **Apple Books compatibility.** When an embedded font is added, export writes (or updates)
  `META-INF/com.apple.ibooks.display-options.xml` with `specified-fonts=true`, which Apple Books
  requires before applying embedded fonts in reflowable books.
- **Rules select marked elements, not tags.** A bare `body p` loses to any class of the book (`.calibre1`) and
  justifies the lines of a centred `<div>`. Export therefore reads each page's own cascade (`StyleResolver`)
  and adds classes that the stylesheet repeats three times (`p.yf-para.yf-para.yf-para`), which outranks the
  book's classes without `!important` or inline styles:
  - `yf-para`: paragraphs with text, and block quotes, that are not centred or right-aligned. Alignment, indent,
    gap, line height and hyphenation apply here only; set-apart lines keep the book's.
  - `yf-font`: the largest elements that hold no heading (with "headings" off), so headings do not inherit the
    font; a book font on inline text or a set-apart line stays.
  - `yf-page`: `<body>` of pages with text (covers and picture pages are left alone). Size, line height and
    margins are page-wide: a heading with no line height of its own follows them.
  - `yf-lh`, `yf-size`: paragraphs whose wrapper sets a line height, and blocks sized in absolute units
    (`12pt`), which would ignore the page's setting. Such blocks all take the page size.
  - Not overridden: the book's `#id` selectors, `style="…"` attributes and `!important`. Paragraphs built from
    `<div>` get font, size, line height and margins but not alignment, indent or gap.
- **Reader-safe CSS (Readium CSS / BlitzTricks / KDP rules).**
  - Never emit `!important` or force foreground/background colors (preserves Night/Sepia modes).
  - Apply `line-height` on `body` with `line-height: inherit` on text blocks (headings excluded) so
    Kobo user controls keep working.
  - Set `font-size` in `%` (relative), `text-indent` / `margin-bottom` in `em`, page margins in `%`.
  - Disable automatic hyphenation (`hyphens: none`) by default because Vietnamese is monosyllabic.
  - Keep `code`, `pre`, `kbd`, `samp`, `math`, and `svg` untouched when overriding `font-family`.
- **Defaults and presets.** Default `ExportStyle` leaves every setting neutral so existing exports
  remain unchanged unless the user selects a preset or option. Three presets are provided:
  `book` (keep book/reader defaults), `novel` (Liberation Serif, justified, 1.3em indent, 1.5
  line height), and `modern` (Open Sans, left-aligned, 0.55em paragraph gap, 1.55 line height).
- **Desktop Live Preview stays CSP-safe (`style-src 'self'`).** No inline `style={{…}}` attributes
  or injected `<style>` tags; the preview maps style options to static Tailwind/CSS classes.

## Consequences
- No new runtime dependencies: `fonttools[woff]` and `tinycss2` are already required.
- Built-in TTF files add ~2 MB to the repository/sidecar package (`--collect-data=yomiflow` picks
  them up automatically).
