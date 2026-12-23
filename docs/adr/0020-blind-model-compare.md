# ADR-0020: Compare two models on the sample chapter, judged blind

**Status:** accepted (2026-12-18)

## Context
Readers pick a model by price or hearsay. Seeing two on their own book helps only if names do not sway the verdict.
Translating the sample twice in the volume would overwrite the first model's lines, and the second run would resume
from them.

## Decision
- **Job `compare`** reads ahead when the notebook is new (kept for the real run), then translates the sample chapter
  once per model. Two equal, `:free` or malformed models are refused before anything is paid.
- **In a scratch copy of the database** (`*.scratch.db`, SQLite backup API) with the chapter reset, using the normal
  engine. Both sides start equal, and the volume's lines, hand edits and cache stay as they were. Each side is one
  model alone, with no fallback.
- **Money:** both sides share one budget from `volume_budget`, run under `volume_lock`, and record their calls on the
  volume as `compare.*`. The cost question quotes about twice a trial chapter.
- **Blind by construction:** the server draws which model is A and, separately, which runs first. Progress shows only
  the turn, and the API gives the models by name and the total cost until a pick exists.
- **Stored as `event` rows** (`compare.run`, `compare.pick`): a one-off record read whole needs no table. The first
  pick stands.
- There is no model setting per series, so the app shows the winner and points to Settings.

## Consequences
- It needs disk space for one more database for a while. A copy left by a crash is deleted by the next comparison once
  it is two days old.
- The pick says what the reader preferred on one chapter and changes no setting.
- A cancelled or over-budget comparison stores nothing; what it spent still counts.
