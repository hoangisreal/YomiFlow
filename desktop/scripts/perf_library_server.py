"""Sidecar with a large invented library, to measure the shelf (``e2e/library-perf.spec.ts``).

Covers are full-size images made in code, as heavy to decode as a real light novel's.
Run: ``uv run python desktop/scripts/perf_library_server.py [--port 8765] [--books 200]``
With ``--build DIR`` it only writes the library there, plus a translated novel with long
chapters, and prints the ids of that novel: what ``perf_app.mjs`` opens the real app on.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import struct
import sys
import tempfile
import zlib
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))  # the fixture builder: no copyrighted text anywhere

from support.epub_builder import Chapter, Resource, build_epub  # noqa: E402

from yomiflow.infra.store import repo  # noqa: E402
from yomiflow.infra.store.db import open_db, transaction  # noqa: E402
from yomiflow.interfaces.sidecar import create_app  # noqa: E402
from yomiflow.usecases.config import Settings  # noqa: E402
from yomiflow.usecases.library.importing import import_epub  # noqa: E402

TOKEN = "e2e-" + "t" * 28  # matches VITE_API_TOKEN in playwright.config.ts; test-only
ORIGIN = "http://localhost:5173"
COVER_SIZE = (1400, 2100)
SERIES_SIZE = 8
LONG_CHAPTER = 2000  # paragraphs, several times a real chapter


def noisy_png(seed: int) -> bytes:
    """An RGB image of ``COVER_SIZE`` whose rows differ, so it neither compresses nor decodes
    like a flat colour."""
    width, height = COVER_SIZE
    rng = random.Random(seed)
    base = bytes(rng.randrange(256) for _ in range(width * 3 + height))
    raw = b"".join(b"\0" + base[y : y + width * 3] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(kind + data)
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = zlib.compress(raw, 1)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def add_books(settings: Settings, count: int) -> None:
    covers = [noisy_png(seed) for seed in range(8)]
    with open_db(settings.db_path) as conn:
        for n in range(count):
            series, volume = n // SERIES_SIZE + 1, n % SERIES_SIZE + 1
            title = f"Invented Series {series} Vol. {volume}"
            book = build_epub(
                settings.data_dir / "next.epub",
                [Chapter("c1.xhtml", "One", f"<h1>One</h1><p>Line of book {n}.</p>")],
                title=title,
                resources=[Resource("Images/cover.png", "image/png", covers[n % 8], "cover")],
            )
            import_epub(
                conn, book, books_dir=settings.books_dir, series=f"Invented Series {series}"
            )


def add_long_novel(settings: Settings) -> dict[str, object]:
    """Two long chapters with every line translated; returns the ids to open them by."""
    rng = random.Random(1)
    words = ["lamp", "river", "quiet", "morning", "letter", "window", "street", "paper"]

    def paragraph(n: int) -> str:
        return f"<p>Line {n}: {' '.join(rng.choices(words, k=rng.randint(6, 45)))}.</p>"

    chapters = [
        Chapter(
            f"c{c}.xhtml",
            f"Chapter {c}",
            f"<h1>Chapter {c}</h1>" + "".join(paragraph(n) for n in range(LONG_CHAPTER)),
        )
        for c in (1, 2)
    ]
    book = build_epub(settings.data_dir / "next.epub", chapters, title="Invented Long Novel")
    with open_db(settings.db_path) as conn:
        volume = import_epub(conn, book, books_dir=settings.books_dir, series="Invented Novel")
        with transaction(conn):
            for segment in repo.list_segments(conn, volume_id=volume):
                repo.write_machine_translation(
                    conn,
                    segment_id=segment.id,
                    text=f"Dòng đã dịch: {segment.source_text}",
                    origin="llm",
                    model="invented",
                    cache_key=None,
                )
        ids = [c.id for c in repo.list_chapters(conn, volume)]
    return {"novel": volume, "chapters": ids}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--books", type=int, default=200)
    parser.add_argument("--build", type=Path)
    args = parser.parse_args()
    data = args.build or Path(tempfile.mkdtemp(prefix="yomiflow-perf-"))
    os.environ["XDG_CONFIG_HOME"] = str(data / "config")  # never the real user's
    os.environ.pop("YOMIFLOW_CONFIG", None)
    settings = Settings(data_dir=data).all_on("echo")
    settings.ensure_dirs()
    add_books(settings, args.books)
    if args.build:
        print(json.dumps(add_long_novel(settings)))
        return 0
    app = create_app(TOKEN, origins=[ORIGIN], settings=settings)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
