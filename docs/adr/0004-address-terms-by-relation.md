# ADR-0004: Vietnamese address terms come from relation attributes and a rule table

**Status:** accepted (2026-12-09, extended 2026-12-10, 2026-12-12 and 2026-12-22)

## Context
Two rounds of prompt tuning fixed same-grade classmates but not pairs whose choice depends on tone; research
shows LLMs cannot reliably self-check honorific choices. Users want something simple and exact: pick a relation
with a Vietnamese label instead of writing TOML.

## Decision
- Reduce no longer picks words. It returns `relation {bond, age, tone}` per edge; a deterministic table
  `bible/xungho.toml` (overridable by `<config>/xungho.toml`) maps relations to a pronoun pair. No matching rule →
  the model's suggestion is kept with `terms_from = llm` and goes to the top of the review list. Each edge stores
  `suggested` so a style change never re-runs Phase 1.
- `age` means rank: age, school year, or status (`older` = the superior).
- School conventions (`modern` style): same-grade students default to `tớ/cậu` (`tôi/cậu` only for deliberate
  distance or adults); long-time teasing friends use `tôi` + `ông`/`bà`; `anh/em` only with evidence of romance,
  senior/junior, or siblings. A same-grade girl in narration is `cô ấy`.
- Strangers that are `cold`/`polite`/`unknown` and older or younger → `tôi` + `anh`/`cô`/`cậu` (younger to an
  older woman: `tôi/chị`), ahead of the age rules.
- `master_servant` bond: master → servant `ta/ngươi` when cold/rough/unknown, servant → master `tôi/ngài`; warmer
  variants and titles are left to the model and surfaced for review.
- `address_style`: `modern` (default, light-novel table) or `classic` (literary fiction). Rules without `style`
  apply to `modern` only; `classic` uses rules marked `style = ["classic"]` (family as before, same-age outsiders
  `tôi` + `anh`/`cô`, other pairs keep the model's suggestion). Changing style recomputes rule-decided edges;
  user-typed edges are kept.
- Honorific cues override the model where the book's own text is evidence: "…senpai" → A is junior (a `classmate`
  bond becomes `senior_junior`; other bonds kept); `onii-`/`onee-`, `-nii`/`-nee`, `aniki`, "big brother/sister" →
  A is junior without changing the bond; "my lord", "milady", "Your Highness/Majesty", `ojou-sama`,
  `goshujin-sama`, "young master" → `master_servant` only when the model said `stranger`/`work`/`unknown`;
  `sensei` → A is junior; bare `-sama` is not a cue. An override sets `doubt` (Vietnamese reason) on the edge.
- Review list (desktop Bible page, `/api/v1/.../bible/address`, `bible --review`): unsettled edges not decided by a
  rule first, then the most-spoken pairs (`pair_lines`). Picking a relation pins the rule's words; no rule → words
  kept and `confirmed`. Editing words by hand sets `terms_from = user`. A broken `xungho.toml` keeps the bible page
  usable with the default table and a warning, but Phase 1 and "apply" stop.
- A saved edit that changes how characters are rendered is kept per volume as a `bible.changed` event, so the offer
  to retranslate their scenes (`pending_characters`) outlives the page and the app. It ends with a `bible.redone`
  event: the `bible-retranslate` job for those characters finished, or the reader dismissed it. No offer when
  every machine line of the volume is newer than the change (one older line keeps it, and the job then redoes all
  scenes of those characters). Other volumes of the series are not offered.
- "The bible may be wrong": when refine is refused because it used a different pair, QA counts those refusals per
  edge; ≥ 4 segments → `bible_suspect` and `doubt` on the edge (not for pinned or user-chosen edges). The pipeline
  pauses after the read-ahead step only when an unreviewed `doubt` edge of this volume exists. Nothing is changed
  automatically: a refusal shows only one side of the pair.

## Consequences
The table encodes light-novel conventions. Benchmarks on a classic novel showed pronoun fixing and refine against
the `modern` table made the translation worse than plain translation (blind votes 27–3), while on a school
light novel the full chain won (14–5, 23–6). So light novels use `translate → fix-pronouns → refine`, books outside
the table's genres use `classic` or plain `translate`, and the QA `pronoun` count is not a quality measure.
