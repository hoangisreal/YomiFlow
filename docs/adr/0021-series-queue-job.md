# ADR-0021: A series queue job in the app, holding every volume of its series

**Status:** proposed (2026-12-18)

## Context
`yomiflow queue` translates a series volume by volume (Phase 1, a stop at the first notebook that is not
approved, then Phase 2) under a whole-series budget, resuming from checkpoints. The app had no equivalent: the
reader opened and started each volume by hand. Jobs were strictly one per volume (ADR-0011), and a `job` row names
one `volume_id`, so a series-wide run did not fit the job table, the SSE stream or the job tray as they were.

## Decision
- A new job kind `series-queue`, started with `POST /api/v1/series/{id}/queue {budget_usd}` and priced beforehand
  with `GET /api/v1/series/{id}/queue/plan` (sum of the per-volume estimates of what is left, readiness of the
  models it needs). It is not a `JobKind`: a volume's job route cannot start it.
- It runs `services.run_series_queue` (what `run_queue` now calls after looking the name up), never with
  auto-approve: the stop for notebook review is the point. Each use case still takes its own volume lock and
  budget; `budget_usd` is the CLI's `--series-budget`.
- The job row points at the volume the queue is on (`repo.move_job` before each paid step, and at the volume it
  stopped at), so the SSE stream, the tray, the shelf chip and that volume's page show it without a schema change
  or a migration. Its progress is spread over the volumes it had left when it started.
- Like the one-button run, the queue never translates with a partial notebook: when chapters failed in reading
  ahead it runs that step again (only those chapters are paid), and if some still fail it stops at that volume with
  the `prescan_failed` error. A notebook changed by that retry waits for a new review.
- While it runs, the `JobManager` holds **every** volume of the series: a volume job there gets 409
  `series_queue_running` instead of being merged into the queue, and archiving one is refused. The queue refuses
  to start (409 `queue_volume_busy`) while any of those volumes runs a job; starting it again returns the running
  queue. Each volume still has at most one job.
- It ends with its own outcome codes (ADR-0011): `queue_done {translated}`, `queue_review {volume_id, ordinal,
  title, translated}`, `queue_failed` / `queue_budget` (the error's code and params, plus the volume),
  `queue_failed_lines {failed}`. A stop or a lost network ends it as `cancelled` / `network_down` like any job.
  `Outcome.status` lets a job end as failed with an outcome of its own.

## Consequences
- A volume imported into the series while the queue runs is neither held nor translated in that run.
- A job row's `volume_id` may change while it runs; clients already key jobs by id and re-read the row.
- The app shows why the queue stopped under the series shelf (with a link to the notebook to approve) and on the
  volume's own page; the reader approves the notebook and presses "Translate whole series" again.
