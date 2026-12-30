# ADR-0004: Vietnamese address terms come from relation attributes and a rule table

**Status:** accepted (2026-12-09, last extended 2026-12-31)

## Context
Prompt tuning fixed classmates but not pairs whose words depend on tone, and models cannot reliably check their own
honorific choices. Users want to pick a relation with a Vietnamese label, not write words.

## Decision
- Reduce returns `relation {bond, age, tone}` per edge; `bible/xungho.toml` (the user may override it) maps it to a
  pronoun pair. `age` means rank: age, school year or status. No rule → the model's words stay
  (`terms_from = llm`) and lead the review list.
- `modern` style (default) follows light-novel convention: same grade `tớ/cậu`, teasing friends `tôi` + `ông`/`bà`,
  `anh/em` only with evidence of romance, seniority or kinship, cold master to servant `ta/ngươi`. `classic` is for
  literary fiction. Changing style recomputes only edges decided by a rule.
- **Elders:** a character the narration calls ông, bà, lão or cụ (`ref_in_narration`) gets `tôi/ông`, `tôi/bà` from
  peers and polite strangers, never `tớ/cậu` or `anh/em`. Close pairs far apart in age keep the model's words.
  People of the same age as an elder count as elders too, and ông/bà tells a gender the notebook does not know.
- **Honorific cues beat the model** where the book itself is evidence: "senpai", `onii-`/`onee-`, `sensei` make A the
  junior; "my lord", `ojou-sama` make `master_servant` when the model saw no closer bond. Bare `-sama` is no cue,
  and neither is a brother's word said to a girl or a sister's word said to a boy: speakers call themselves that. An
  override leaves a `doubt` on the edge.
- Picking a relation pins the rule's words; typing words sets `terms_from = user`, and no recompute touches them.
- A saved change is kept per volume (`bible.changed`), so the offer to retranslate those scenes outlives the page. It
  ends with `bible.redone` or once every machine line is newer.
- **The bible may be wrong:** when refine is refused in ≥ 4 segments for using another pair, QA raises
  `bible_suspect` and marks the edge. Nothing changes by itself: a refusal shows one side of the pair only. The
  pipeline pauses for review only when this volume has an unreviewed `doubt`.
- **The translation may know better** (added 2026-12-25): when it marks another pair as "on purpose" (`|p=`) in ≥ 4
  lines and ≥ 80% of the pair's lines with telling words use it, the notebook page offers that pair (`spoken_pairs`).
  The marks propose, the text decides, so a mood (15 of 89 lines on a real volume) offers nothing. The user takes it or
  keeps theirs; both pin the edge. Taking it offers no retranslation, as the lines already say so, and an edge from an
  earlier volume gets a new anchor at this one. It never pauses a run.

## Consequences
The table encodes light-novel conventions. In blind votes, pronoun fixing and refine against `modern` made a classic
novel worse (27–3 for plain translation) and a school light novel better (14–5, 23–6). So other genres use `classic`
or plain `translate`, and the QA `pronoun` count is not a measure of quality.
