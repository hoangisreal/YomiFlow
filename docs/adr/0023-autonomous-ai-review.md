# ADR-0023: Autonomous AI review, targeted issue resolution, and quality audit

**Status:** accepted (2026-12-21, amended 2026-12-29)

## Context
After the whole chain readers still went through open QA findings by hand. Research on literary post-editing agrees on
four points: repair flagged lines instead of rewriting everything, never let a weaker model edit a stronger one,
verify an edit before trusting the evaluator that asked for it, and leave clean or rejected lines alone.

## Decision
- **Off by default** (`auto_review = false`), with its own optional model `review` (else `prescan_reduce`). It also runs
  alone: jobs `auto-review` and `resolve-issues`, `yomiflow review`. It runs under the volume lock and budget and
  refuses `:free` models.
- **Resolve loop** (`translate/reviewer.py`): at most 2 rounds over open findings, never on `human_locked` lines,
  batched by scene with ±2 lines of context. The model answers per line:
  - `fix`: passes the same guards as refine and the Phase 2 parser, so no `⟦…⟧` code enters the book. (v0.1.3 stored
    some: export cuts them, QA flags them as `leaked_note`.) A rejected line is frozen for round 2.
  - `dismiss`: closes the finding by fingerprint and records the reason.
  - `escalate`: leaves it open for the reader.
- **Consistency check**, only when volume-level findings are open; it recommends and changes nothing.
- **How much is read** (`review_depth`, added 2026-12-26): `sample`, the default and the audit below, or `whole`.
- **Whole read** (`translate/reading.py`): every translated line against its source, in parts of at most 40 lines cut
  between scenes where possible, chapters in parallel. The answer is a list of errors: line, kind (`meaning`,
  `address`, `term`, `style`), `major` or `minor`, the wrong words quoted, a suggested line. It **changes no text**.
  - A finding whose quote is not in the line it names is dropped: that is the check on an evaluator that makes things
    up. Hand-edited lines and lines changed since are left out of the report and of its verdict.
  - The reader can take a suggested line (`apply_suggestion`). It is written as their own hand edit: checked for
    tags, locked, and refused once the line is no longer the text that was read.
  - Or take them all, filtered by kind (`apply_suggestions`, added 2026-12-27: a real volume lists over 100 minor
    ones). Never automatic: the reader confirms. A line whose findings do not all suggest the same text is left, for
    taking one rewrites the whole line and the others would go unseen. One "apply all" can be undone, for the lines
    nobody touched since (ADR-0007), until a reset, start-over or notebook redo.
  - A false alarm can be dismissed; it is keyed by the line as read, so another review does not bring it back.
  - It gives counts and coverage, no 0-100 score: the scores of the sample stayed at 92-93 on seven real reviews that
    fixed nothing.
  - Each part is an `event` row keyed by the exact request, model, effort and `READ_VERSION`, so a stopped run goes on
    where it was and only what changed is read again. Four failed parts in a row end the reading. A volume read in
    part does not count as reviewed (`auto_cycle_current`): the next automatic run does the rest of the reading and
    nothing else, and one that gets no further settles it, for some models refuse some scenes for good. A volume
    reviewed before this existed counts.
- **Audit of a sample:** up to 12 lines per chapter scored on terminology (0.3), address (0.3) and style (0.4). Each
  chapter's answer is an `event` row keyed like a part of the whole read (added 2026-12-29), so a stopped audit goes on
  where it was and a later one asks only about chapters whose sample, notebook entries or number of findings changed.
- **Several scenes at once** (added 2026-12-29): the requests of an Auto-Resolve round all show the lines as the round
  found them, so they are sent together, up to `concurrency`, like the chapters of the audit and the short pronoun fixes.
  Decisions are still written one scene at a time.
- **A stopped review goes on where it was** (added 2026-12-29; before, a stop in the last step paid for all the earlier
  ones again). After each reply that was carried out, one `review.cycle` event per volume says which steps are done
  and what they came to. It counts only for the same request, model, effort, checks and notebook, and while no
  line was rewritten since: a hand edit starts the review anew, also one made while the review ran. Which lines the second translation has answered is read from
  `translation_attempt`. A finished review is done again when the reader asks for it; the pipeline's own
  (`auto_review` switched on) is not, unless the model left something unanswered.
- **What the review rewrites stays read** for the refine passes and the pronoun step before it (added 2026-12-29).
  Their checkpoints are keyed by the text, so every rerun paid them to go over the review's own corrections, and an
  edit of theirs then started the review anew.
- **A score is never made up.** A chapter whose audit fails has none and is counted in `chapters_unscored`. `ready`
  needs 80% of the sampled chapters scored, `minor_review` 50%.
- Reports are `event` rows, so there is no migration.
- ADR-0025 runs this review automatically in the automatic mode and adds one bounded redo pass over remaining
  findings before the audit; the report marks that cycle.

## Consequences
- Prompt changes bump `RESOLVE_VERSION`, `CONSISTENCY_VERSION`, `AUDIT_VERSION` or `READ_VERSION`.
- Whole read measured on 2026-12-26 with `bench/story_bench.py review` (three self-written stories, one of them
  Japanese and never looked at while the prompt was written; every line read clean and with two sets of planted
  errors): `gemini-helium-low` found 129 of 131 major errors and all 21 minor ones, with 4 false alarms in 670 clean
  lines, none called major. The planted errors are plain ones (a negation, a number, the wrong pronoun), so this is an
  upper bound for a real book.
- On one real volume (2,339 lines, translated by the same model) it named 27 lines, none major. Read by hand, about 22
  were right: a time of day turned round, idioms taken word for word, the wrong pronoun in narration. The sample
  audits of that library had named none. At `medium` it named 83, among them 24 of the 27, for 2.3 times the output
  tokens. Of the 59 new ones about 50 were right, one of them a proportion turned round. So the level matters more on
  a real book than on planted errors, where `low` already found nearly all.
  Settings therefore suggest `medium` for a whole read.
- **What a whole read finds is not corrected by itself.** The rule set beforehand was at most 1 edit in 50 for the
  worse. On 2026-12-26 its findings, style apart, went through Auto-Resolve on copies of two real volumes
  (`gemini-helium-medium`, 119 edits). On the second volume the two versions were read without knowing which was new:
  of 80 edits 47 were better, 30 no different, 3 worse, one of them clearly. On the first, read knowing the finding,
  about 33 of 39 were better and 2 worse. That is 3 clear errors in 119, or 5 with the slight ones, over the limit. Only
  9 of the findings were `major`, too few to decide on those alone. One reader judged, and both books were
  translated by the same model.
- Before `auto_review` or `refine_mode = "editor"` (about 5× the cost, ADR-0006) becomes a default, run a blind
  comparison (`bench/blind_pack.py`).
