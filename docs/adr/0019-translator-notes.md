# ADR-0019: Translator's notes are opt-in per series and exported as EPUB footnotes

**Status:** accepted (2026-12-18)

## Context
Readers of fan translations expect a few short notes for puns, food and customs. Notes change the prompt, the output
and the cost, so a series that did not ask for them must see no change at all, down to the bytes.

## Decision
- **A switch in the bible, off by default** and left out of the JSON while off, so digests, checkpoints and caches of
  other series stay valid. With notes off the prompt and its version are the old ones (a test pins the hash).
- **Prompt:** a note is `⟦n#tn|nội dung⟧` at the end of its line, using the side channel of speech notes. At most one
  per line, ≤ 40 words, only for what a Vietnamese reader cannot infer.
- **Parsing never fails a line.** Every `⟦…⟧` is cut from the text whether the option is on or off; empty, unclosed or
  oversized notes are dropped.
- **At most 5 per chapter**, enforced in code. The earliest win: a term is best explained where it first appears.
- **Stored in `translation.notes`** beside the speech notes, so cache, re-import and replay carry them. Editing a note
  neither locks the line nor pays for a second refine. Only the translation pass writes notes; other passes keep them.
- **Hand edits:** a note on a locked line survives every run. On other lines a retranslation may replace it.
- **Export** adds a `noteref` link and an `<aside epub:type="footnote">` at the end of the document, plus a small
  stylesheet; EPUB 2 books get a `<div>`. Without notes the book is byte for byte the same.
- **QA** warns about long and repeated notes.

## Consequences
Turning notes on affects only what is translated afterwards; turning them off hides stored ones from export and QA.
The section adds about 200 cached tokens.

## Not adopted
A table for notes: the string already follows its line everywhere. Notes from refine: they would compete for the cap
and could rewrite one the reader approved.
