# ADR-0020: Compare models on the sample chapter, judged blind

**Status:** accepted (2026-12-18, two to six models since 0.3.2, one model at several efforts 2026-12-26)

## Context
Readers pick a model by price or hearsay. Seeing several on their own book helps only if names do not sway the verdict.
Translating the sample twice in the volume would overwrite the first model's lines, and the second run would resume
from them.

## Decision
- **Job `compare`** reads ahead when the notebook is new (kept for the real run), then translates the sample chapter
  once per side, two to six of them. A side is a model and its reasoning effort, so one model can be compared with
  itself at another effort. Repeated sides, `:free` or malformed models are refused before anything is paid.
- **In a scratch copy of the database** (`*.scratch.db`, SQLite backup API) with the chapter reset, using the normal
  engine. All sides start equal, and the volume's lines, hand edits and cache stay as they were. Each side is one
  model alone, with no fallback.
- **Money:** the sides share one budget from `volume_budget`, run under `volume_lock`, and record their calls on the
  volume as `compare.*`. The cost question names how many times the chapter is translated.
- **A model that stops for good drops out** and is named at once with its reason; what the others wrote is paid for
  and kept, also when the budget ends the run. Fewer than two finished sides is an error.
- **Blind by construction:** the server draws which model is which side and, separately, the order they run in.
  Progress shows only the turn, and the API gives the models by name and the total cost until a pick exists. The
  reader may mark the best side per passage; counts, costs, times and failed lines show after the pick.
- **Stored as `event` rows** (`compare.run`, `compare.pick`): a one-off record read whole needs no table. The first
  pick stands.
- There is no model setting per series: a button makes the winner the Translate model, at the effort it won
  with, for every volume.

## Consequences
- It needs disk space for one more database for a while. A copy left by a crash is deleted by the next comparison once
  it is two days old.
- The pick says what the reader preferred on one chapter; only that button changes a setting.
- A cancelled comparison stores nothing; what it spent still counts.
