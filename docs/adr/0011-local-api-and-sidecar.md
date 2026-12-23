# ADR-0011: One token-guarded local API (`/api/v1` + SSE) for the app and `serve`

**Status:** accepted (2026-12-09; HTMX web UI removed 2026-12-13)

## Context
Loopback binding, Origin checks and CORS cannot tell processes on the same machine apart, so a local server
without authentication is reachable by any local program and by DNS-rebinding pages. The earlier HTMX UI had
drifted from `/api/v1` guards and was one more attack surface.

## Decision
- One JSON API, `/api/v1/*` (pydantic), with thin routes over `services/`. OpenAPI is snapshotted and generates
  the TypeScript client. There are no server-rendered pages.
- **Sidecar:** the Tauri shell picks a random token and passes it on **stdin** (never argv); the sidecar binds port
  0, prints `READY <port>` and exits when stdin closes; the shell waits for `/api/v1/health` and kills the process
  group on exit. The WebView keeps the token in memory only.
- **`yomiflow serve`** listens on loopback only, mints and prints a token, and accepts dev origins (`--origin`) that
  must be loopback URLs.
- Every request needs the bearer token. `web/app.py` also rejects unknown Host headers and cross-origin writes, and
  sends `default-src 'none'; frame-ancestors 'none'`.
- **SSE** `GET /api/v1/events` reads the `job` table every 0.5 s (so it also sees CLI jobs) and emits full job states
  with volume cost; each (re)connect gets a snapshot (running jobs + latest 20). The client reads it with `fetch` +
  a stream reader because `EventSource` cannot send an `Authorization` header; the token is never in a URL.
- Several windows, serve and the sidecar can share a database. A running job holds the file lock
  `<data>/locks/job-<id>.lock` from before its row is visible until the row is closed; a lock that can be taken
  means the owner is dead, and any open window then closes the row as `interrupted` (at start, on Stop, and every
  2 s from the event stream). `<data>/jobs.lock` stays for versions up to 0.1.3, whose rows have no lock of their
  own (2026-12-22).
- `POST /jobs/{id}/stop` for a job of another window writes a `job.stop` event that the owner reads every second;
  409 `job_other_window` when the owner cannot be asked. A job's last write is retried for ten minutes on new
  connections (409 `job_not_saved` on Stop meanwhile) while its volume is free again at once (2026-12-22).
- One job per volume; a series queue job holds every volume of its series while it
  runs (ADR-0021, 2026-12-18).
- A finished job carries a stable `outcome` code plus `outcome_data` numbers (e.g. `pipeline_review`,
  `{"pairs": 2}`; stale rows get `interrupted`). Clients branch and translate on these; `message` stays the
  Vietnamese text for the CLI, for running-job progress and for codes a client does not know yet.
- User-facing errors carry a stable code too (`yomiflow.shared.errors.coded`, added 2026-12-15): an API error body is
  `{"detail", "code", "params"}` and a failed job adds `error_code` plus the same params to `outcome_data`. The
  app says `errors.<code>` in its own language and falls back to the Vietnamese `detail` for unknown codes, so
  the CLI keeps its Vietnamese messages and older apps keep working. A model error without a code gets one by
  its kind (`llm_unavailable`, `llm_rate_limited`…, never a class name), and a 422 body adds
  `code=invalid_request` with the field names while keeping FastAPI's `detail` list (2026-12-16).
- The shell has no opener: `POST /open-link` (https only) and `POST /open-downloads` let the sidecar launch the
  system browser / file manager; the page never names a path (2026-12-16).
- `PUT .../bible {bible, revision}` requires `revision` (= `Bible.digest()` at GET) and returns 409 if the bible
  changed meanwhile; duplicate ids or dangling references → 422. Hand edits lock; broken placeholders → 422; edits
  on archived volumes → 409. Downloads are served only from the library's `out/` folder.
- Destructive bulk actions recompute their targets server-side from the filter parameters.
- The API never listens on the LAN. Sending books to a phone over OPDS is a separate, read-only, PIN-guarded
  listener that serves only `out/` and is started by hand through `/api/v1/sharing/opds` (ADR-0016, 2026-12-18).
- A `flock` per volume guards every paid use case; `backup` uses the SQLite backup API and runs before migrations
  (to a temporary name, renamed once whole; an unusable earlier copy is replaced, 2026-12-22).

## Consequences
Browser-mode use goes through the desktop frontend's dev server with `VITE_API_BASE`/`VITE_API_TOKEN`.
