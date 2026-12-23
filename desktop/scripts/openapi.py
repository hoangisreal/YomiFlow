"""Dump the sidecar's OpenAPI schema for the frontend's generated types (ADR-0011).

Run: ``uv run python desktop/scripts/openapi.py desktop/app/openapi.json`` then
``pnpm --dir desktop/app gen:api``. A test keeps the committed file in sync with the code.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from yomiflow.interfaces.sidecar import create_app
from yomiflow.usecases.config import Settings


def schema() -> str:
    # The app may still hold its SQLite file open; Windows then refuses the delete.
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        app = create_app("x" * 32, settings=Settings(data_dir=Path(tmp)))
        return json.dumps(app.openapi(), ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("desktop/app/openapi.json")
    out.write_text(schema(), encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
