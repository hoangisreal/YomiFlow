# ADR-0011: One token-guarded local API (`/api/v1` + SSE) for the app and `serve`

**Status:** accepted (2026-12-09, last extended 2026-12-25)

## Context
Loopback, Origin checks and CORS cannot tell programs on one machine apart. A local server without authentication is
open to any of them, and to pages that use DNS rebinding.

## Decision
- One JSON API with thin routes over `services/` and no server-rendered pages. Its OpenAPI snapshot generates the
  TypeScript client.
- **Every request needs the bearer token**, never in a URL or argv. The shell passes it to the sidecar on stdin; the
  sidecar prints `READY <port>` and exits when stdin closes. `serve` prints its own and accepts loopback origins only.
  Unknown Hosts and cross-origin writes are refused. The API never listens on the LAN (ADR-0016 is a separate app).
- **SSE** `/api/v1/events` reads the `job` table every 0.5 s, so it sees CLI jobs too, and starts with a snapshot. The
  client uses `fetch`, because `EventSource` cannot send the token.
- **Several processes share a library.** A job holds `locks/job-<id>.lock` while it runs; a lock that can be taken
  means the owner died, and the row closes as `interrupted`. Stop reaches another window as a `job.stop` event. A
  job's last write is retried for ten minutes. `jobs.lock` serves versions up to 0.1.3.
- One job per volume; a series queue holds all of its series (ADR-0021). A `flock` per volume guards every paid use
  case, whoever starts it.
- **Stable codes, translated by the client:** a job ends with `outcome` and `outcome_data`; an error is
  `{"detail", "code", "params"}` (`shared/errors.py`). `detail` stays Vietnamese for the CLI and unknown codes.
- **Writes are guarded:** the bible needs the `revision` it was read at (409 when stale), a bad placeholder is 422, an
  archived volume 409. Bulk actions recompute their targets on the server. Downloads come from `out/` only, and
  `/open-link` takes https only; the page never names a path. That holds in the shell too: on Linux, where WebKitGTK
  hides dropped files from the page, the shell lists what was dropped and hands out those files by number.
- Migrations start with a backup through SQLite's backup API, renamed once whole.

## Consequences
In a browser the app runs from Vite's dev server with `VITE_API_BASE` and `VITE_API_TOKEN`.
