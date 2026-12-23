# ADR-0026: A persisted job log and one shared run monitor

**Status:** accepted (2026-12-24)

## Context
A long cast or translation call can leave the volume page at 0% with one line. Readers could not tell a slow model
from a stuck one, a retry from a failure, or see which model was working; refreshing or reopening lost earlier
progress. The job row and SSE already carried the current stage and message, and the plan knew the route; missing
were full cost counters, the models, and a durable history.

## Decision
- `job_log` stores progress lines (`job_id`, `at`, `progress`, `message`). `JobManager` writes one in the same
  transaction as the job row's progress, drops identical consecutive updates and appends the final outcome; each
  job keeps its newest 1,000 lines.
- `GET /api/v1/jobs/{job_id}/log` returns the newest page oldest-first with `before_id`/`limit`; unknown jobs are
  404. Logs survive restarts.
- A job SSE event carries the full `volume_cost` summary (tokens, calls, cache) and `PipelinePlan` names
  `stage_models`. No new model calls or state.
- One `RunMonitor` is shared by the volume page's running panel and the new Monitor screen: phase rail, current
  activity, elapsed/ETA, spend and cap (or that it is off), tokens, models, route switches, retries, step costs and
  the log. Monitor lists every active job and queue, then recent finished jobs with logs; the screens cannot
  disagree.
- The app's pipeline series queue frames its progress with the pipeline step label (`1/5 Đọc trước: …`,
  `2/5 Dịch: …`) so the rail and model selection read it; it still runs only those two stages.

## Consequences
- Migration 0010, the route and its model join the OpenAPI snapshot; the app uses generated types.
- History is bounded and older lines pruned; step costs reuse the existing endpoint and SSE remains the one live
  job stream.
- No prompt, provider, pricing or pipeline behaviour changes; the monitor is read-only apart from Stop. Engine and
  CLI lines are unchanged; only the app's series job adds its step frame.
