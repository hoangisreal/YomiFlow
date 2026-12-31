# ADR-0022: EPUB export styling and embedded Vietnamese fonts

**Status:** accepted (2026-12-21; styling by marked elements 2026-12-22)

## Context
Readers want a font with Vietnamese letters and basic typography (size, line height, alignment, indent, margins) on
e-ink and phones, without the book being rebuilt.

## Decision
- **Optional illustration captions (2026-12-31):** use chapter raster images, selected by opaque
  identifier, not user-supplied paths. Manual Vietnamese text belongs to this export only. Insert
  it as text after the image or enclosing picture, preserving the original bytes and following text.
  Listing and viewing images is local; no automatic upload or change of model.
- **Still an edit of the original DOM:** one added stylesheet, `yomiflow-style.css`, linked last, and font files under
  `Fonts/`. The default style is neutral: exports stay the same until the user picks something.
- **Built-in fonts are full four-face TTF families** (Liberation Serif, Open Sans; OFL): Kobo and Apple Books do not
  reliably fake bold or italic, and older readers lack WOFF2.
- **The user's fonts** live in `<data>/fonts/<id>/`, are parsed with `fontTools`, and missing letters are reported.
- **Subsetting is on by default** (Vietnamese, ASCII and the book's own characters): 70–85% smaller. If it fails, the
  whole font is embedded.
- Apple Books applies embedded fonts only with `specified-fonts=true` in its options file, so export writes it.
- **Rules select marked elements, not tags.** A bare `body p` loses to any class of the book and would justify centred
  lines. Export reads each page's cascade and adds classes, repeated three times in the selector to outrank the
  book's without `!important`: `yf-para` (text that is not set apart), `yf-font` (largest elements without headings),
  `yf-page` (pages with text), `yf-lh` and `yf-size` (blocks that would ignore the page's setting). The book's ids,
  `style="…"` and `!important` still win.
- **Reader-safe CSS:** no `!important` and no colours (night modes), `line-height` on `body` and inherited (Kobo's
  controls), relative units, no hyphenation (Vietnamese is monosyllabic), `code`, `math` and `svg` left alone.
- The app's live preview uses static classes, because of the CSP.

## Consequences
No new dependency. The built-in fonts add about 2 MB. Paragraphs built from `<div>` get font, size and margins, but not
alignment, indent or gap.
