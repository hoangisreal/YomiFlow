# ADR-0023: Autonomous AI review, targeted issue resolution, and quality audit

**Status:** accepted (2026-12-21)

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
- **Audit:** up to 12 lines per chapter scored on terminology (0.3), address (0.3) and style (0.4).
- **A score is never made up.** A chapter whose audit fails has none and is counted in `chapters_unscored`. `ready`
  needs 80% of the sampled chapters scored, `minor_review` 50%.
- Reports are `event` rows, so there is no migration.
- ADR-0025 runs this review automatically in the automatic mode and adds one bounded redo pass over remaining
  findings before the audit; the report marks that cycle.

## Consequences
- Prompt changes bump `RESOLVE_VERSION`, `CONSISTENCY_VERSION` or `AUDIT_VERSION`.
- Before `auto_review` or `refine_mode = "editor"` (about 5× the cost, ADR-0006) becomes a default, run a blind
  comparison (`bench/blind_pack.py`).
