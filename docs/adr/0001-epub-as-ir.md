# ADR-0001: The original EPUB DOM is the intermediate representation

**Status:** accepted

## Context
Books are retail EPUBs (polished shells, subset fonts) and fan or Calibre builds (span soup). The output must stay a
valid EPUB 3 with its CSS, pictures, TOC and manifest. Rebuilding a book from extracted text loses all of that.

## Decision
- Edit the original XHTML in place. Segmentation turns inline markup into placeholders `<tN>…</tN>` / `<tN/>`; the
  model sees only that. A validator rejects missing, extra, mistyped or badly nested ones before the DOM is touched.
- Clean span soup from the computed style. A body font without Vietnamese glyphs is dropped. Text is stored as NFC.
- A change in segmentation output bumps `PIPELINE_VERSION` (`segment/structure.py`; a fingerprint test forces it).
  Export matches segments by (document, position, hash) and warns when a re-import is needed.
- Re-import makes a new volume and archives the old one; translations carry over by (document, hash), then by text.
  Hand edits are always kept and locked. `remove` only archives too.
- `polish` fixes quotes, glued words and spacing on write and on export, never in hand edits.

## Consequences
A volume cut by older rules must stay exportable. Since version 10, export compares its rows with the old and the new
rules and keeps the better match. A translated giant line has no counterpart after a re-import, so export says how
many such lines would be paid for again.

## History of `PIPELINE_VERSION`
| Version | Change |
|---|---|
| 4 (2026-12-07) | footnotes in `<aside>`, loose text in `<li>/<td>/<dd>`, dialogue in `‘…’` |
| 5, 6, 7 (2026-12-15) | malformed XHTML keeps a bare `&` · comments make no empty segment · a paragraph over `SEGMENT_MAX_CHARS` (2,000) is cut between sentences: one line past the output limit failed on every run |
| 8 | script and style inside prose are copied whole |
| 9 (2026-12-18) | Japanese sources (ADR-0018); English unchanged |
| 10 (2026-12-22) | long text is cut wherever it sits (after `<br/>`, beside blocks, in a `<center>` around a chapter) |
| 11 (2026-12-22) | text in `<address>`, `<pre>`, `<figure>`, `<main>`, `<details>`; a page listed twice is read once |
