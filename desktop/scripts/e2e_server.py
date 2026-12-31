"""Sidecar for the Playwright E2E run: echo provider (no paid call), a fresh temp library holding
one generated book, fixed test token. Started by ``desktop/app/playwright.config.ts``.

Run: ``uv run python desktop/scripts/e2e_server.py [--port 8765]``
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))  # the fixture builder: no copyrighted text anywhere

from support.epub_builder import SCENE_BREAK_BODY, Chapter, Resource, build_epub  # noqa: E402

from yomiflow.infra.store.db import open_db  # noqa: E402
from yomiflow.interfaces.sidecar import create_app  # noqa: E402
from yomiflow.usecases.config import Settings  # noqa: E402
from yomiflow.usecases.library.importing import import_epub  # noqa: E402

TOKEN = "e2e-" + "t" * 28  # matches VITE_API_TOKEN in playwright.config.ts; test-only
ORIGIN = "http://localhost:5173"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    data = Path(tempfile.mkdtemp(prefix="yomiflow-e2e-"))
    # The secret-store choice and config.toml live in the config dir, outside the data dir:
    # without this the settings test would rewrite the real user's ~/.config/yomiflow.
    os.environ["XDG_CONFIG_HOME"] = str(data / "config")
    os.environ.pop("YOMIFLOW_CONFIG", None)
    settings = Settings(data_dir=data).all_on("echo")
    settings.ensure_dirs()
    book = build_epub(
        data / "fixture.epub",
        [
            Chapter("c1.xhtml", "Chapter One", SCENE_BREAK_BODY),
            Chapter(
                "c2.xhtml",
                "Chapter Two",
                '<h1>Chapter Two</h1><p>“Hi,” said Rin.</p><p><img src="../art.png" alt=""/></p>',
            ),
        ],
        resources=[
            Resource(
                "art.png",
                "image/png",
                base64.b64decode(
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
                ),
                "art",
            )
        ],
        title="Little Fixture Novel",
    )
    with open_db(settings.db_path) as conn:
        import_epub(conn, book, books_dir=settings.books_dir, series="Fixture Series")
    app = create_app(TOKEN, origins=[ORIGIN], settings=settings)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
