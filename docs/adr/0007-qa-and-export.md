# ADR-0007: QA only reports; hand edits are inviolable; exports are re-validated

**Status:** accepted

## Decision
- **Hand edits (`human_locked`) are never overwritten**: a guard in the transaction, a SQL condition and a trigger.
  Locks spread to other volumes by `source_hash` only for sentences of 40 characters or more.
- **QA warns and changes nothing.** It is negative: only pronouns the active edge forbids are flagged, with filters
  for third persons and nouns (`anh ấy`, `cô giáo`, `bà con`); a dropped pronoun is fine.
- Other line checks: leftover English, length, placeholders, quotes, utterance count, and `echo`, an answer ≥ 80%
  similar to its source, which is an error. Volume checks: `glossary_drift` (an approved term used in < 50% of ≥ 3
  segments), `bible_suspect` (ADR-0004) and `pronoun_flip`.
- "Ignore" is stored by fingerprint (segment, code, message, translation), so a new translation shows it again.
- **Every export is reopened and checked:** `mimetype`, `container.xml`, OPF, well-formed pages, no `<tN>` left.
  `epubcheck` is optional.
- `stale` lines block an export over `/api/v1` (409) unless `allow_stale`; the CLI warns.
- **Bilingual export** (opt-in) stays an edit of the DOM: each translated body block gets a copy of its original
  before it (`yf-src`). Ids move to the copy, so every link has one target. Headings, captions, lists and notes stay
  Vietnamese only. It has its own identifier and file name, to sit beside the plain export.
- The Review Desk's layers (Source, Draft, Final) come from `translation_attempt`; there is no extra table.
