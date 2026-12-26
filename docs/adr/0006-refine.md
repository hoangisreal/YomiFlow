# ADR-0006: Refine is an optional diff-only edit that must not make QA worse

**Status:** accepted (2026-12-07, last revised 2026-12-26)

## Context
A second pass catches meaning errors and calques, but an editor model can also break locked terms, swap pronouns,
answer with meta text, or silently shorten passages.

## Decision
- `refine` edits scene by scene, diff-only, T ≤ 0.3, output ≤ 8k. An edit is refused if it adds
  `placeholder/quotes/utterances/pronoun/english/repeat/glossary` findings versus the draft (`glossary` and `pronoun`
  are compared per item), returns meta answers ("OK", "no change"…), or shrinks a segment by > 45% (draft ≥ 40 chars).
  The address table always wins, and the edit must pass the draft's listener notes.
- Two passes, picked by `refine_mode`: `session` (default, `rev-v5`) holds one review conversation per chapter part, on the translation's own
  prefix (rules, source): each scene adds its current draft, pairs and QA hints, so an agent that keeps the
  conversation is sent only that. Until `rev-v4` every scene replayed the translation session, which an agent
  cannot resume: agy read 0% from its cache, now 61% on 6 short scenes, with edits of the same number and kind.
  A scene the conversation does not show as it ended up (not asked, failed, an edit refused) comes with the next
  question. An API with a prefix cache pays more for it, as drafts are no longer cached replay (`REFINE_RATIO`).
  `editor` sends EN+VI per scene to the stronger reduce model — about 5× the cost, but
  an independent editor catches errors the translator skips.
- `both` (#164, off by default): the `session` pass, the check, then the `editor` pass by the review model on scenes
  that still have an open finding (policy `findings`), which includes what the translate model reported as
  `refine_unresolved`. One lock and one budget. An edit of the second pass on a scene the first one has read is
  recorded for the first as well, at once, or the next run would proofread the scene again; a scene the first pass
  failed on is not. The second pass keeps its own checkpoints (`+findings`), so an earlier `editor` pass over
  everything does not hide a new finding. The `flagged` policy was no use here: it also keeps
  scenes with three or more characters, 96-100% of the text of eight real volumes, against 0-32% with a finding.
- Checkpoints are keyed `version@model@thinking` + the hash of the scene's current translation, not the bible digest,
  so a glossary edit does not refine the whole volume again, while retranslated or hand-edited scenes are refined.
- `unresolved` (`ref-v5`/`rev-v4`): an error the model sees but cannot fix confidently is returned as `? [n] reason`.
  Each batch records a `refine.unresolved` event (segment → hash of the translation before the pass); `run_qa`
  rebuilds `refine_unresolved` findings while that text is unchanged.

## Consequences
Measured again on 2026-12-24 (a self-written story of 97 lines, `gemini-helium-low` as translator): `session` changed 5
lines, nearly all for the better; an independent editor (`claude-haiku-5-5`, low), with this prompt or a shorter one,
changed 12, some for the worse. A gate that keeps an edit only when a blind judge prefers it in both orders did not
help: Haiku approved its own bad edits, and the two judges mostly disagreed. So `session` stays the default. One small
sample with weak models, judged by its author: a strong editor was not tried.

Tried and removed: a "read the Vietnamese alone first, argue against yourself" step (`rev-v3`) made the model timid
and lost blind comparisons 6–4 and 8–3.
