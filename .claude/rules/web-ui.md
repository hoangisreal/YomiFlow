---
paths:
  - src/yomiflow/web/**
  - src/yomiflow/sidecar.py
  - tests/test_web.py
  - tests/test_api_v1*.py
---

# Web layer (FastAPI `/api/v1` + SSE)

- Thin routes: logic lives in `src/yomiflow/services.py`; background jobs go through `src/yomiflow/web/jobs.py`
  (one job per volume).
- No server-rendered pages: new features go to `/api/v1` and the desktop app.
- Look entities up with `repo.get_*`; `NotFoundError` → 404 (not 409/500). Every new route gets a test with a
  missing id.
- Destructive bulk actions recompute the target list server-side from the filter parameters, never trust ids
  sent by the page; no filter → require an explicit `all` flag or return 400.
- Serving files from inside an EPUB: look the entry up with `zipfile.ZipFile.getinfo` and cap its size; test
  `../`, absolute paths and missing entries → 404.
- Listen on localhost only; reject unknown Host headers and cross-origin writes (`web/app.py`). Every real
  server needs a bearer token: the sidecar reads it from stdin, `serve` mints and prints one.
- After changing `/api/v1`, regenerate the OpenAPI snapshot and the TypeScript client (see `AGENTS.md`).
- Tests use `TestClient` from `yomiflow.web.app.create_app` (no token unless the test is about auth).
