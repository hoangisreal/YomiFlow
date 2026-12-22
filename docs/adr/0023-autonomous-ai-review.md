# ADR-0023: Autonomous AI review, targeted issue resolution, and quality audit

**Status:** accepted (2026-12-21)

## Context
Even after `translate → pronoun-fix → refine (session) → qa`, readers still had to inspect open QA
warnings (`pronoun`, `glossary`, `refine_unresolved`, `english`, `quotes`, `echo`…) and volume-level
drift findings (`glossary_drift`, `pronoun_flip`, `bible_suspect`) in the Inbox before trusting an
export. Research on document-level literary post-editing shows four consistent findings:
- **Segment-level targeted repair** outperforms blanket document-level rewrites (ACL 2026).
- **Ceiling & anchor effect:** a refiner must be at least as strong as the translator; a weaker
  refiner degrades quality (ACL 2026).
- **MQM-APE / verification:** filtering noisy evaluator flags through actual edit + regression
  verification eliminates false-positive edits (COLING 2025).
- **Lock-on-Clean (TEaR):** freezing clean or already-rejected lines across passes prevents
  over-editing and runaway token spend (NAACL 2025 Findings).
- **MAS-LitEval:** scoring literary translation along Terminology (0.3), Narrative/Address
  Consistency (0.3), and Style (0.4) yields an interpretable overall quality score (OTQS).

## Decision
- **Independent `review` stage & configurable `refine_mode`.**
  - `config.toml` / `Settings` gains an optional `review` model choice (defaults to
    `prescan_reduce` when unset) and `[run]` keys `refine_mode = "session" | "editor"` (default
    `"session"`) and `auto_review = false` (default `false` so existing runs stay cheap unless
    opted in).
  - The pipeline cost estimate accounts for `editor` mode when selected (~5× `session` per
    ADR-0006).
- **Targeted Auto-Resolve loop (`translate/reviewer.py`, `res-v2`).**
  - Runs at most 2 bounded rounds over open segment-level QA issues (never `human_locked`, never
    `override`/`untranslated`).
  - Batches flagged lines by scene with ±2 surrounding context lines, active address edges, and
    narrator metadata.
  - Returns structured JSON decisions per line: `fix`, `dismiss`, or `escalate`, each with a short
    Vietnamese reason.
    - `fix` passes every existing guard (`check_line`, `refine_problem`, `length_problem`,
      `qa_checks.regressions`) and writes through `repo.write_machine_translation`. Rejected lines
      are frozen (Lock-on-Clean) so round 2 does not retry them. The `text` of a fix goes through
      the Phase 2 line parser first, so no `⟦…⟧` note code can enter the book; the stored notes
      are kept as they are. `res-v1` asked for the codes inside `text` and v0.1.3 stored them:
      export cuts such codes and QA flags the line (`leaked_note`).
    - `dismiss` resolves the finding via fingerprint (`repo.resolve_qa_issue`) and records a
      `review.auto_dismiss` event with the AI's reason for full auditability.
    - `escalate` leaves the finding open, freezes the line, and records `review.escalated`.
- **Volume-level consistency check (`cons-v1`).**
  - Triggered only when `glossary_drift`, `pronoun_flip`, or `bible_suspect` findings are open;
    produces concise structured recommendations stored with the report.
- **MAS-LitEval quality audit (`aud-v1`).**
  - Samples up to 12 translated segments per chapter (spread across beginning/middle/end) and scores
    Terminology (0.3), Narrative/Address Consistency (0.3), and Style (0.4) on a 0–100 scale.
  - Computes weighted OTQS and verdict (`ready` | `minor_review` | `needs_attention`), combining
    model scores with real open-issue counts and actions taken.
  - A chapter whose audit call fails has no score (null): it is left out of the averages and counted in
    `chapters_unscored`; a score computed from QA counts never stands in for the model's. If the model scored no
    sampled chapter there is no overall score. `ready` needs at least 80% of the sampled chapters scored,
    `minor_review` at least 50%; below that the verdict is `needs_attention`.
  - Stored in the existing `event` table (`kind = "review.audit"`): no SQLite migration needed.
- **Output caps** are 8k tokens (resolve) and 4k (consistency, audit), plus the translator's reasoning reserve when
  thinking is on, never above `max_output_tokens`.
- **Runs under `volume_lock` and `volume_budget`**, refuses `:free` models, and exposes both
  one-button pipeline integration (`auto_review=true`) and standalone buttons (`auto-review` and
  `resolve-issues` jobs + `yomiflow review`).

## Consequences
- No new dependencies and no database schema migration.
- Prompt changes bump `RESOLVE_VERSION`, `CONSISTENCY_VERSION`, and `AUDIT_VERSION`.
- Before switching `auto_review` or `refine_mode="editor"` on by default, run a blind comparison
  with `bench/blind_pack.py` on a real chapter copy (`--data-dir`, `--budget`).
