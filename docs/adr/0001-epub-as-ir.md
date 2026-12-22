# ADR-0001: The original EPUB DOM is the intermediate representation

**Status:** accepted

## Context
Input books are retail EPUBs (polished shells, subset fonts) and fan/Calibre EPUBs (span soup). Readers use
KOReader, Moon+ Reader, ReadEra, Foliate and Calibre, so the output must stay a valid EPUB 3 with its CSS,
illustrations, TOC and manifest intact. Rebuilding a book from extracted text loses all of that.

## Decision
- Edit the original XHTML DOM in place. Segmentation (`segment/`) turns inline markup into placeholders
  `<tN>…</tN>` / `<tN/>`; the model only ever sees placeholder text, never raw XHTML.
- On write-back a validator rejects missing, extra, duplicated, mistyped or wrongly nested placeholders with a
  typed error before anything touches the DOM.
- Clean span soup from computed style (keep italics/bold that come from classes). If a body font lacks
  Vietnamese glyphs, drop its `@font-face`/`font-family`; special fonts are only reported. Set
  `lang`/`xml:lang="vi"` and `dc:language=vi`.
- `PIPELINE_VERSION` (`segment/structure.py`) is bumped whenever segmentation output changes; a fingerprint test
  forces the bump. Export matches segments by (document, position, hash), so a version mismatch warns the user
  to re-import.
- Re-import creates a new volume and archives the old one (no rows are deleted); translations carry over by
  (document, hash) and then plain text; hand edits are always kept and locked. `remove` also only archives. A
  duplicate sha256 in the same series is refused unless `--force`.
- `polish` runs on write and on export: straight quotes → curly, split words glued across tags, add the missing
  space after `:` (except title tokens like `Re:` prefixes and URIs) and after sentence punctuation before an opening quote.
  Hand edits (locked, or human/override origin) skip it: export prints them as typed, in NFC.

## Consequences
Any change to segmentation needs a version bump and a re-import path. Text is stored as Unicode NFC.

## History
- 2026-12-07: `PIPELINE_VERSION = 4` — footnote text in `<aside>`, loose text in `<li>/<td>/<dd>` with block
  children, dialogue in single quotes `‘…’`.
- 2026-12-15: `PIPELINE_VERSION = 5` — malformed XHTML keeps a bare `&`; a block start closes an open `<p>`.
- 2026-12-15: `PIPELINE_VERSION = 6` — an HTML comment (`<!-- page 12 -->`) or processing instruction no
  longer makes an empty segment. Only books with such nodes change; export re-stamps the rest.
- 2026-12-15: `PIPELINE_VERSION = 7` — a paragraph longer than `SEGMENT_MAX_CHARS` (2,000) is cut between
  sentences of its own text into unattributed `<span>`s, each one segment; the book keeps one `<p>`. One line past
  the output limit could not be halved and failed on every run.
- `PIPELINE_VERSION = 8` — script and style elements inside prose are copied whole, never shown as text.
- 2026-12-18: `PIPELINE_VERSION = 9` — Japanese sources (ADR-0018); English output is unchanged.
- 2026-12-22: `PIPELINE_VERSION = 10` — text past the limit is cut wherever it sits: after a `<br/>` when a line holds
  one sentence, in loose text beside blocks, and inside a `<center>`/`<font>` that wraps a whole chapter (its blocks
  become segments of their own). Such a chapter was one segment that failed, and was paid for, on every run. Shorter
  text gives the same segments as version 9. A page without `xmlns` or named in another letter case is read too.
  A giant segment that was translated must not be lost: for a volume imported before version 10, export compares the
  stored rows with both rule sets and keeps the older one when it matches better; the volume then keeps its version.
  Export asks for a re-import only when a giant line is still untranslated or a chapter was missing. Re-import keeps
  every line that is cut the same way; a translated giant line has no counterpart and is reported as lost; whenever
  export advises a re-import it also says how many translated long lines would be paid for again.
- 2026-12-22: `PIPELINE_VERSION = 11` — text outside paragraphs is segmented: `<address>`, each line of a `<pre>` (its
  line breaks and indents stay; `<code>` is left alone), loose text in `<figure>`, `<main>`, `<details>`. Other text
  gives the same segments as version 10. The new lines move the numbers of those below them, so export of an older
  volume compares both rule sets as above; a re-import adds the missing lines. A page the spine lists twice is read once.
