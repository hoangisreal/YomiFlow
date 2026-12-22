# ADR-0003: Phase 1 builds a reviewed series bible (map → reduce)

**Status:** accepted

## Context
Vietnamese needs a pronoun pair for every speaker → listener pair, and names/terms must stay consistent across a
whole series. A scene-level translator cannot see enough of the book to decide either.

## Decision
- Phase 1 (`prescan/`, `bible/`): cast list → per-chapter **map** (English facts with quotes; ≤ 3 turns per pair,
  ≤ 60 turns per chapter, output ≤ 8k tokens) → **reduce** with a stronger model → the user reviews and pins.
  Phase 2 only reads the bible and never edits it.
- Cast/map checkpoints are keyed `@PROMPT_VERSION@model` (`p1-v*`). A failed chapter map is skipped by reduce
  and retried alone next time. `REDUCE_VERSION` (`red-v*`) covers the reduce and edge-fix prompts and is recorded
  in the `prescan.done` event; its checkpoint has its own key (input, version, model), so changing it never re-maps
  a volume.
- A reduce reply without characters while the cast list names some (`{}`, an error object, the notebook wrapped in
  another key) is asked for once more, then ends Phase 1 with `notebook_unusable`. It is never stored, and one stored
  by an older version is not reused. With an empty cast list an empty notebook is accepted;
  with at most two names (often just an unnamed narrator) an explicit `"characters": []` is accepted when the model
  repeats it.
- Map interactions whose `quote` (≥ 16 chars) does not occur in the chapter text are dropped before
  checkpointing (guards small models against invented relations).
- Address edges A→B carry anchors (volume, chapter, segment) and an event. `self_term`/`other_term` must be
  Vietnamese pronouns (`bible/terms.py`); names and honorifics go to `call_name`. Code detects the points where
  a character starts calling someone differently and hints them to reduce.
- Cross-volume consistency: reduce for volume N > 1 receives the series' existing edges ("established; change only
  with new evidence in this volume"). Approving a volume's bible confirms its `proposed` edges, so later volumes can
  only propose changes; `queue --auto-approve` does not confirm (nobody actually reviewed).
- Glossary holds only proper names and setting-specific terms; entries identical to the source are dropped.
  Phase 2 treats approved entries as mandatory and `proposed` ones as hints; an entry's `note` is printed with it
  (insertion order kept so the prompt prefix stays cacheable).
- `merge_bibles` merges two characters only when one's primary name equals the other's name or alias; sharing
  only an alias (a nickname others use) means two people, and the shared alias is dropped from the later one.
- The bible is JSON (one per series, plus hashed snapshots). Pinned edges can only be proposed against. Re-running
  Phase 1 replaces only that volume's `proposed` entries; load → merge → save happens in one transaction. Per-chapter
  narrators live in `bible.pov`.

## Consequences
Address quality depends on review; ADR-0004 makes that review a matter of picking relations, not words.

## History
- 2026-12-09: alias-only merges stopped (a real run merged a heroine into the narrator).
- 2026-12-09: `p1-v7` adds map tones `teasing` and `cold`, matching reduce's `relation.tone`.
