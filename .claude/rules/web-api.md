---
paths:
  - src/yomiflow/web/**
  - src/yomiflow/sidecar.py
  - tests/web/**
---

# Local API (`/api/v1` + SSE), jobs, OPDS

Rules
- Thin routes: logic in `services.py` or `pipeline.py`. No server-rendered pages. Long work is a job, not a request.
- Look entities up with `repo.get_*`; `NotFoundError` → 404. Wrap calls in `_store_call` / `_edit_call` / `_call`,
  which map typed errors to a status and a code. Every new route gets a test with a missing id.
- Bulk actions recompute their targets server-side from the filter, never trust ids of the page; no filter → an
  explicit `all` flag or 400.
- Files inside an EPUB: `zipfile.ZipFile.getinfo` and a size cap; test `../`, absolute paths and missing entries.
- A job's row is `running` exactly while its process holds `locks/job-<id>.lock` (`JobLock`): start one only through
  `JobManager`, which also passes on a Stop from another window (event `job.stop`), closes rows of dead processes
  (`sweep`) and retries a last write that failed (`_save_later`). Never set a job's status elsewhere.
- Loopback only: `install_loopback_guard` (Host, Origin) and a bearer token on every request (sidecar: from stdin;
  `serve`: minted and printed). The LAN listener (`web/opds.py`) is a separate read-only app; never mount the API there.
- **The API contract is snapshotted.** After any change to a route, body or returned model:
  `uv run python desktop/scripts/openapi.py desktop/app/openapi.json && pnpm --dir desktop/app gen:api`

Add a route: use case in `services.py` → body model and route inside `router()` in `web/api_v1.py`, next to its
neighbours → snapshot → test in `tests/web/` → UI (`desktop-ui.md`).

Add a job kind: `JobKind` + a branch in `job_fn` returning an `Outcome` + `_stages_for` in `web/jobs.py`; in
`desktop/app/src/locales/` `status.kinds.<kind>` and `jobs.outcome.<code>` in both languages; `PAID` in
`desktop/app/src/lib/volume.ts` when it costs money.

Map (`src/yomiflow/`)
- `web/api_v1.py`: `router` (every route, grouped: volumes, jobs, compare, series queue, bible, reference, presets,
  term sets, segments, issues, rules, export, fonts, events, connections, settings, secrets; find one with
  `grep -n '@r\.' src/yomiflow/web/api_v1.py`), `UploadLimit` (new upload paths join `UPLOAD_PATHS`), `_http`,
  `_http_error`, `_validation_error`, `install`
- `web/jobs.py`: `JobManager` (one job per volume; `start_series` holds a series), `job_fn`, `start_checked`
  (readiness before start), `series_queue_fn`, `JobWatcher` (rows → SSE events)
- `web/app.py`: `create_app` for `yomiflow serve`
- `web/guards.py`: `install_loopback_guard`, `SECURITY_HEADERS`
- `web/opds.py`: `OpdsShare`, `create_opds_app`, `scan_books`, `Lockout`
- `sidecar.py`: `main` (token on stdin, `READY <port>`), `create_app`, `TokenAuth`

Tests use `TestClient` on `yomiflow.web.app.create_app`; no token unless the test is about auth.
