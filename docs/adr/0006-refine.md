# ADR-0006: Refine is an optional diff-only edit that must not make QA worse

**Status:** accepted (2026-12-07, revised 2026-12-08 and 2026-12-10)

## Context
A second pass catches meaning errors and calques, but an editor model can also break locked terms, swap pronouns,
answer with meta text, or silently shorten passages.

## Decision
- `refine` edits scene by scene, diff-only, T ≤ 0.3, output ≤ 8k. An edit is refused if it adds
  `placeholder/quotes/utterances/pronoun/english/repeat/glossary` findings versus the draft (`glossary` and `pronoun`
  are compared per item), returns meta answers ("OK", "no change"…), or shrinks a segment by > 45% (draft ≥ 40 chars).
  The address table always wins, and the edit must pass the draft's listener notes.
- Two modes: `session` (default) replays the cached Phase 2 session and asks for a self-review after each scene —
  input is almost all cache hits; `editor` sends EN+VI per scene to the stronger reduce model — about 5× the cost, but
  an independent editor catches errors the translator skips.
- Checkpoints are keyed `version@model@thinking` + the hash of the scene's current translation, not the bible digest,
  so a glossary edit does not refine the whole volume again, while retranslated or hand-edited scenes are refined.
- `unresolved` (`ref-v5`/`rev-v4`): an error the model sees but cannot fix confidently is returned as `? [n] reason`.
  Each batch records a `refine.unresolved` event (segment → hash of the translation before the pass); `run_qa`
  rebuilds `refine_unresolved` findings while that text is unchanged.

## Consequences
Tried and removed: a "read the Vietnamese alone first, argue against yourself" step (`rev-v3`) made the model timid
and lost blind comparisons 6–4 and 8–3.
