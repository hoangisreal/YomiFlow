# ADR-0005: Phase 2 translates scene by scene in cached multi-turn sessions

**Status:** accepted (amended 2027-01-01)

## Context
Input tokens dominate the cost, and cheap providers cache only an exact byte prefix they have already seen. Without
the address table and recent context in view the translator drifts.

## Decision
- **Three tiers with a byte-stable prefix:** (1) system: style guide, format, characters, terms; (2) per part
  (≤ 11k tokens): address table, narrator, source text, the last 20 lines of the previous part; (3) per scene: the
  segments, speech notes, and the address pairs of those present, because tier 2 is 30–40k tokens away by then.
  Parts of a chapter run in order, chapters in parallel.
- **Answers** are `[n] translation ⟦n#k|sp>to⟧`. A line without a number joins `[n]` only when it provably belongs.
- **Batches by output:** about 2.4 × the source tokens, kept under 80% of `max_output_tokens`; a cut batch is halved.
  A VI/EN length under 0.45 or a suspected merge asks for a repair.
- **Errors:** a refusal (400/422) goes to a fallback of another family for that scene. 401–404, no quota, or three
  failed sessions without a success stop the run. A failed database write stops every chapter.
- **Failed lines are rescued** after the volume's scenes (`rescue.py`). Tags are first put right in code, when the
  source leaves no doubt where they go (`mend`). Scenes lost to an outage are translated again in their chapter. What
  is still missing (at most 40 lines or 5% of the run) is asked in small requests of its own, with the neighbours,
  characters and terms of those lines, from each model left: the route's, then the review model. A repair inside the
  session resends 27–41k tokens for about 100, and the bad attempt stays in view. A spare model that is misspelled or
  gone is skipped. Later passes work on the lines beside one that stays missing.
- **Forgotten speaker notes are asked alone**, once, when most of a scene lacks them: without them no address check can
  look at the scene, and the codes cost a few hundred output tokens.
- **`scene_turn` keeps the exact bytes sent** and is never overwritten; every later pass replays it. That raised the
  cache hit of `pronoun_fix` from 81.9% to 99.0%.
- **Stop** in the app finishes the scene at work; Ctrl-C sends nothing more, but saves replies on their way.
- **Retranslating after a bible change** never deletes: lines turn `stale` and keep their text until replaced. The
  scenes are recorded (`bible.redo`), so a rerun does only the rest. Only a new translation (a redo of the line too)
  takes the mark off: a review, a refine or a pronoun fix passes such a line by (`repo.current`, `repo.editable`).
- **Starting over** (`start_over`) marks every machine line `restart` and calls no model. Such a line counts as not
  translated, so the ordinary run asks for it, past the text cache, and goes on after a stop; its old text stays
  readable. No later step pays to edit it (`repo.editable`). `reread` also drops the Phase 1 checkpoints. The same CLI
  command run again goes on (`unfinished_start_over`); another model, notebook choice or set of chapters, or `--fresh`,
  starts anew.
- **Redo of selected lines** replays the session and adds one turn with a reason per line; locked lines are skipped.
- Thinking is off: `low` burned about 10k reasoning tokens per scene.

## Consequences
A prompt change bumps `p2-v*` and the cache key. Editing an earlier part costs later parts one cache miss.

## Local experiment — Core v2 (2027-01-01, not the default)

The opt-in translation pass uses an immutable source index, not live cross-chapter
answers. Independent chapters may start longest first; batches within a scene stay
ordered. Use a stable system prefix, a scoped source window and only prior evidence.
An edge must be both effective and known; undated legacy rules are editorial defaults.
A window cache hit requires the actual message prefix and request, not just source text.
Existing saved translations remain checkpoints, not cache entries: compare engines on
separate copies. Preserve the scene-level request/answer for later editing, as with
v1 split batches. Do not infer provider cache hits from local reuse.

### Bounded AGY continuation (0.8 candidate)

For AGY only, keep a chapter's consecutive successful windows as exact alternating
turns up to the session budget. Each new user turn contains both the source window
and its request. Start over on a route change, skipped window, repair, cache hit or
chapter boundary. Never replay a later chapter or synthesize an assistant reply.
The cache key includes the actual history. The generic API path stays stateless.
