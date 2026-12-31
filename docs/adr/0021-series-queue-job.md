# ADR-0021: A series queue job in the app, holding every volume of its series

**Status:** accepted (2026-12-18)

## Context
`yomiflow queue` translates a series volume by volume and stops at the first notebook to review. The app had no
equivalent, and a `job` row names one volume (ADR-0011).

## Decision
- **Wait and resume (2026-12-31):** desktop translation, prescan, pipeline and series jobs keep
  their job lock while the network is down or the subscription quota is exhausted. Show the next
  attempt, let Stop interrupt the wait, and re-enter the checkpointed use case (not a reset).
  Do not retry a budget, login or refusal. A manual model switch is local to the worker:
  stop and ask the reader to check the configured route rather than silently reverting on retry. Closing the app cancels the job; on a later launch the
  reader can continue the saved work, without a surprise model call.
- Job kind `series-queue`: `POST /api/v1/series/{id}/queue {budget_usd}`, priced beforehand by
  `GET …/queue/plan`. A volume's job route cannot start it.
- It runs the CLI's `services.run_series_queue`, never with auto-approve: the stop for review is the point. Each step
  takes its own volume lock and budget.
- The row points at the volume at work (`repo.move_job`), so SSE, the tray and the volume's page show it without a
  schema change.
- It never translates with a partial notebook: failed chapters are read again, once, and if some still fail it stops
  there with `prescan_failed`.
- While it runs, the `JobManager` holds **every** volume of the series: another job there gets 409
  `series_queue_running`, and archiving is refused. It does not start while one of them is busy
  (`queue_volume_busy`); starting it again returns the running queue.
- It has its own outcome codes: `queue_done`, `queue_review`, `queue_failed`, `queue_budget`, `queue_failed_lines`.
- ADR-0025 adds `series-auto`, the automatic mode: full automatic pipeline per volume, notebook approved by the run,
  outcome `queue_auto_done`; it never stops for review.

## Consequences
- A volume imported into the series meanwhile is neither held nor translated in that run.
- A job's `volume_id` may change while it runs; clients key jobs by id.
- The app says why the queue stopped; the reader approves the notebook and starts it again.
