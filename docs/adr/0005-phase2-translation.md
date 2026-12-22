# ADR-0005: Phase 2 translates scene by scene in cached multi-turn sessions

**Status:** accepted

## Context
Cost is dominated by input tokens, and the cheapest providers only cache an exact byte prefix already sent. The
translator also needs the address table and the previous context in view, or it drifts.

## Decision
- **Three-tier prompt with a byte-stable prefix:** (1) system — anti-"machine-convert" style guide, output format,
  characters, terms; (2) per chapter part — the active address table, narrator, the source text (scenes separated
  by `— Cảnh mới —`) and the last 20 EN/VI lines of the previous part (that tail is in `context_hash`); (3) per
  scene — the segment list, speech notes and the address pairs of the characters in the scene (the tier-2 table
  is 30–40k tokens away and gets forgotten). Sessions are sequential within a part, parallel across chapters; a part
  is ≤ 11k tokens.
- **Answer format:** `[n] translation ⟦n#k|sp>to⟧` (`|p=…` only for a deliberate deviation from the table). The
  parser joins an unnumbered line to `[n]` only when it can prove it belongs there.
- **Batching by output budget:** output ≈ 2.4 × source tokens, so a batch is ≤ 80% of `max_output_tokens`; a cut
  batch is halved. VI/EN length < 0.45 (source ≥ 80 chars) or a suspected merged segment triggers a repair turn.
- **Errors per scene:** 400/422 (including content filters) → a fallback of another family for that scene, then mark
  the scene failed and continue. 401/402/403/404 or exhausted quota stop the run; ≥ 3 failed primary sessions with
  no success stop the run. Transient errors are retried and then fail only that scene.
- **Ctrl-C** sends no further request, retries and repair turns included; replies already on their way are saved. Stop
  in the app is softer: a scene that started is finished.
- **A failed database write** (e.g. a full disk) in one chapter stops the others: their replies could not be saved.
- **`scene_turn` stores the exact bytes sent** and is never overwritten by fix/review/refine. History always replays
  the original turns; only the scene being fixed is shown in its current form; the previous-part tail reads the
  original turns except hand-locked lines, which always propagate. Measured on one volume: `pronoun_fix` cache hit
  81.9% → 99.0%.
- Retranslating after a bible change never deletes first: the affected lines (hand-locked ones aside) are flagged
  `stale` before the first call and keep the old text until replaced. The run records its scenes (event `bible.redo`),
  so after a stop the same request with the same notebook redoes only the scenes still to do.
- Thinking is off by default (`low` burned ~10k reasoning tokens per scene).
- **Redo selected lines** (`redo-v1`, job `segments`): replay the scene's session (cache hit), add one turn "Retranslate
  segments [n]…" with a reason per line (user note, else open QA findings). Only the asked lines are written; locked
  lines and unfinished scenes are skipped.

## Consequences
Prompt changes bump `p2-v*` (and the cache key). Editing an earlier part costs one cache miss for later parts.
