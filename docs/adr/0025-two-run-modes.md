# ADR-0025: Two run modes — the readable pipeline and the automatic one-click run

**Status:** accepted (2026-12-23)

## Context
The one-button pipeline (ADR-0013) still stops for notebook review and leaves AI review (ADR-0023), issue
resolution and retranslation of remaining findings to the reader. Readers asked for a mode that finishes the whole
run after one cost confirmation. Multi-agent translation and planning agents add large token costs with uncertain
quality gains when the steps are already known and ordered; the workflow itself is predictable and must stay inside
the volume/series budget and the `human_locked` guard.

## Decision
- Two run modes exist in the same app, chosen per volume and per series; `pipeline` stays the default and is
  unchanged. `auto` is a second job kind (`auto`) and a second series kind (`series-auto`), not a new build.
- Automatic mode uses the same steps, checkpoints, progress protocol and cost question (including the cap), but:
  - approves the notebook itself (`confirm_edges=False`), never stopping for flagged pairs;
  - always runs the AI review, whatever `auto_review` says, in one cycle: bounded Auto-Resolve, then one bounded
    retranslation pass (`AUTO_REDO_ROUNDS = 1`, at most `MAX_REDO_LINES` lines) over the lines whose findings remain,
    one more Auto-Resolve round, consistency check and a single audit report;
  - skips that cycle when the newest audit already came from automatic mode and is newer than every rewrite
    (`auto_cycle_current`), so stop-and-continue does not pay for it again;
  - stops on failed translation lines and partial notebooks exactly as pipeline mode does; never exports and never
    starts on import.
- Orchestration is deterministic code with hard iteration caps; no LLM planner. The existing reviewer is the
  evaluator-optimizer loop, extended with the bounded redo pass.
- The planner/queue (`plan`, `queue_plan`, `queue_volumes`) takes `mode`; the automatic series queue prices the full
  automatic pipeline and includes translated volumes without a current automatic review.

## Consequences
- The API snapshot carries `mode` on plans and queue bodies; new outcome codes `auto_done`, `auto_done_open`,
  `queue_auto_done`; the audit report gains `auto_cycle`, `redo_rounds`, `redo_written` (no migration).
- The redo pass runs inside the reviewer's volume lock through a lock-free `redo_segments` helper shared with
  `retranslate_segments`.
- Estimator gains `AUTO_REDO_RATIO` (a guide, to calibrate from recorded calls); `AUTO_REVIEW_RATIO` applies in
  automatic mode even when the setting is off.
- A reader who prefers the gates keeps pipeline mode; the automatic mode's leftover findings are shown for review.
