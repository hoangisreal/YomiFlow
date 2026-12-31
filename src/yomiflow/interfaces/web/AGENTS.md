# `web/` — local API (`/api/v1` + SSE), jobs, OPDS

## Rules
- Thin routes: logic in `services/` or `pipeline.py`. No server-rendered pages. Long work is a job, not a request.
- Look entities up with `repo.get_*` (`NotFoundError` → 404). Wrap calls in `store_call` / `edit_call` / `call`
  (`errors.py`). Every new route gets a test with a missing id.
- Bulk actions recompute their targets server-side from the filter; no filter → an explicit `all` flag or 400.
- Files inside an EPUB: `getinfo` and a size cap; test `../`, absolute paths and missing entries.
- A job's row is `running` exactly while its process holds its lock (`JobLock`): start one only through
  `JobManager`, which also handles Stop from another window (`job.stop`), dead processes (`sweep`) and failed last
  writes (`_save_later`). Never set a job's status elsewhere.
- Loopback only: `install_loopback_guard` (Host, Origin) and a bearer token on every request. The LAN listener
  (`opds.py`) is a separate read-only app; never mount the API there.
- **The API contract is snapshotted.** After any change to a route, body or returned model:
  `uv run python desktop/scripts/openapi.py desktop/app/openapi.json && pnpm --dir desktop/app gen:api`
- New route: use case → body model and route in `routes/<area>.py` → snapshot → test in `tests/interfaces/web/` → UI.
- New job kind: `JobKind` + a function returning an `Outcome` in `_WORK` + `_stages_for`; strings `status.kinds.<kind>`
  and `jobs.outcome.<code>`; `PAID` in `lib/jobs/volume.ts` when it costs money.

## Files
- `api_v1.py`: `router` (puts the areas together), `install`
- `routes/` has one module per area, each with `add_routes`; find a route with `grep -rn '@r\.' routes/`:
  `routes/volumes.py` (shelf, import, covers, costs), `routes/library.py` (move, renumber, series, reset),
  `routes/imports.py` (books waiting to be imported, the sample),
  `routes/jobs.py` (runs, log, queue, compare, route), `routes/notebook.py`, `routes/segments.py` (lines, find and replace), `routes/checks.py` (issues, QA rules,
  replacement rules), `routes/export.py` (including `images`, `image`), `routes/events.py` (SSE), `routes/app_settings.py` (connections, keys,
  budgets, sharing)
- `errors.py`: `http_error`, `store_call`, `edit_call`, `call`, `on_validation_error` (typed error → status + code),
  `CatchCrash` (anything else → a 500 with a reference to the log)
- `uploads.py`: `UploadLimit`, `UPLOAD_PATHS`, `save_upload`
- `jobs/manager.py`: `JobManager` (one job per volume; `start_series`, `idle_volumes`), `JobLock`, `Outcome`, `resumable`
- `jobs/kinds.py`: `JobKind`, `_WORK` (what each kind does), `job_fn`, `start_checked` · `jobs/series.py`: `series_queue_fn`
  (pipeline and automatic modes), `start_series_queue`
- `jobs/watch.py`: `JobWatcher`, `JobEvent` (rows + cost → SSE events)
- `auth.py`: `TokenAuth`, `api_lifespan` (also used by the sidecar)
- `app.py`: `create_app` for `yomiflow serve` (the desktop's process is `sidecar.py`)
- `guards.py`: `install_loopback_guard`, `SECURITY_HEADERS`
- `opds.py`: `OpdsShare`, `create_opds_app`, `scan_books`, `Lockout`

Tests: `tests/interfaces/web/` (`TestClient` on `yomiflow.interfaces.web.app.create_app`). ADRs: 0011, 0016, 0021.
