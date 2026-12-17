---
paths:
  - src/yomiflow/store/**
  - "**/*.sql"
---

# SQLite store

- stdlib `sqlite3` only; every query uses `?`/`:name` parameters, never f-string SQL.
- Migrations: `NNNN_<slug>.sql` numbered without gaps in `src/yomiflow/store/migrations/`; never edit a
  committed migration; no `BEGIN`/`COMMIT`/`PRAGMA user_version` inside the file (`migrate()` in `store/db.py`
  handles that).
- Writes happen inside `transaction(conn)` (`BEGIN IMMEDIATE`) from `store/db.py`; every translation write goes
  through the `human_locked` guard in `store/repo.py` (plus the SQL condition `human_locked = 0`).
- `translation_attempt` is append-only; archive instead of deleting (`remove`, reimport).
- `repo.py` returns pydantic models, never `sqlite3.Row`.
- DB errors raise the classes in `store/errors.py` (`StoreError`, `NotFoundError`, `HumanLockedError`,
  `MigrationError`); never `except Exception: pass`.
- Tests use `tmp_path` and call `settings.ensure_dirs()` before `connect(settings.db_path)`.
