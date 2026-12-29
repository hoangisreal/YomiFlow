# ADR-0025: Two run modes — the readable pipeline and the automatic one-click run

**Status:** accepted (2026-12-23, amended 2026-12-29)

## Context
The one-button pipeline (ADR-0013) still stops for notebook review and leaves AI review (ADR-0023), issue
resolution and retranslation of remaining findings to the reader. Readers asked for a mode that finishes the whole
run after one cost confirmation. Multi-agent translation and planning agents add large token costs with uncertain
quality gains when the steps are already known and ordered; the workflow itself is predictable and must stay inside
the volume/series budget and the `human_locked` guard.

## Decision
- Two run modes exist in the same app, chosen per volume and per series. The app opens in `auto` (changed
  2026-12-24: one click is the goal), or in `pipeline` when the volume was last run that way; the CLI is unchanged. `auto` is a second job kind (`auto`) and a second series kind (`series-auto`), not a new build.
- Automatic mode uses the same steps, checkpoints, progress protocol and cost question (including the cap), but:
  - approves the notebook itself (`confirm_edges=False`), never stopping for flagged pairs;
  - always runs the AI review, whatever `auto_review` says, in one cycle: bounded Auto-Resolve, then one bounded
    retranslation pass (`AUTO_REDO_ROUNDS = 1`, at most `MAX_REDO_LINES` lines) over the lines whose findings remain,
    one more Auto-Resolve round, consistency check and a single audit report;
  - skips that cycle when the newest audit already came from automatic mode and is newer than every rewrite
    (`auto_cycle_current`), so stop-and-continue does not pay for it again; one stopped halfway goes on
    where it was (added 2026-12-29, ADR-0023);
  - stops on partial notebooks exactly as pipeline mode does, and never starts on import;
  - ends by exporting the EPUB into the library's folder (changed 2026-12-24: "one click" means the reader gets the
    book; the step costs nothing). The series queue takes up a volume again while its newest EPUB is older than its
    newest line (`export_current`). When nothing waits for a model, a rerun
    writes just the book, free (`models_done`; since 2026-12-29 also when that book is there already): it asks for no key, price or budget, and a line edited meanwhile never turns it into a paid
    run (`export_only_changed`).
- **A few failed lines do not stop a run, in either mode** (changed 2026-12-24; before, any failed line did, and one
  line that two models got wrong five times kept a whole volume from being edited and checked). Up to
  `max(5, 2 %)` of the volume's lines may stay in the original: they are findings with the reason of the last try,
  the outcome names their number, and the volume counts as not finished, so another run asks only for them. More
  failed lines than that, an exhausted budget or quota, and account errors still stop after the step at work.
- Orchestration is deterministic code with hard iteration caps; no LLM planner. The existing reviewer is the
  evaluator-optimizer loop, extended with the bounded redo pass.
- The planner/queue (`plan`, `queue_plan`, `queue_volumes`) takes `mode`; the automatic series queue prices the full
  automatic pipeline and includes translated volumes without a current automatic review.

## Consequences
- The API snapshot carries `mode` on plans and queue bodies; new outcome codes `auto_done`, `auto_done_open`,
  `queue_auto_done`; runs that export end with `auto_exported`, `auto_exported_open` or `auto_exported_missing` instead,
  and a pipeline or queue that went past failed lines with a `…_missing` code; a book that lacks anything else ends
  with `auto_exported_check` or `queue_auto_done_check` (faults of the source book and epubcheck do not count); the
  audit report gains `auto_cycle`, `redo_rounds`, `redo_written` (no migration).
- The redo pass runs inside the reviewer's volume lock through a lock-free `redo_segments` helper shared with
  `retranslate_segments`.
- Estimator gains `AUTO_REDO_RATIO` (a guide, to calibrate from recorded calls); `AUTO_REVIEW_RATIO` applies in
  automatic mode even when the setting is off.
- A reader who prefers the gates keeps pipeline mode; the automatic mode's leftover findings are shown for review.
