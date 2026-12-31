"""Books waiting to be imported: read once, shown with a guess, imported when the reader agrees
(ADR-0028). Each one is a folder in ``<data>/staging`` with the file and what it is called; nothing
is in the library until it is imported."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import time
from pathlib import Path

from pydantic import BaseModel

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.cover import has_cover, read_cover
from yomiflow.content.formats import Kind, probe
from yomiflow.content.formats.calibre import require_calibre
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang, kana_share, normalize
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import book_sample, file_sha256
from yomiflow.usecases.library.naming import guess_place
from yomiflow.usecases.services.volumes import Imported, import_book

logger = logging.getLogger(__name__)

KEEP_S = 24 * 3600
_ID = re.compile(r"[0-9a-f]{32}")  # also what keeps an id from naming another folder
_HEAD_BYTES = 1 << 16


class SameBook(BaseModel):
    volume_id: int
    series_name: str
    ordinal: int


class Incoming(BaseModel):
    """A book that waits, and where it seems to belong."""

    id: str
    name: str  # the reader's file
    kind: Kind
    title: str
    series: str
    known_series: bool  # ``series`` is on the shelf already
    volume: int | None  # None: the book does not say
    same_book: SameBook | None  # this very file, already on the shelf
    has_cover: bool
    language_warning: bool = False


def _unlikely_source(sample: str, label: str | None) -> bool:
    """A prompt to verify, never a third segmentation mode. Avoid guessing on short fragments."""
    if kana_share(sample) >= 0.02:
        return False
    if label and normalize(label) is None and label.lower() not in {"und", "mul"}:
        return True
    letters = [c for c in sample if c.isalpha()]
    return len(letters) >= 100 and sum(not c.isascii() for c in letters) > 0.12 * len(letters)


def _root(settings: Settings) -> Path:
    return settings.data_dir / "staging"


def _folder(settings: Settings, incoming_id: str) -> Path:
    folder = _root(settings) / incoming_id
    if not _ID.fullmatch(incoming_id) or not (folder / "about.json").is_file():
        raise coded(
            StoreError("sách này không còn trong hàng chờ nhập; hãy thêm lại tệp"), "import_gone"
        )
    return folder


def stage_book(settings: Settings, upload: Path, name: str) -> Incoming:
    """Take a file (it is moved) and say what it is. An EPUB is opened, so a broken or protected
    one is refused here; other formats are only recognised, and converted by the import."""
    with upload.open("rb") as fh:
        head = fh.read(_HEAD_BYTES)
        kind = probe(head, name, zip_path=upload)
    warning = kind == "txt" and _unlikely_source(head.decode("utf-8", errors="ignore"), None)
    title, collection = Path(name).stem, None
    if kind == "epub":
        book = EpubBook.open(upload, name=name)
        warning = _unlikely_source(book_sample(book), next(iter(book.metadata("language")), None))
        title, collection = " ".join(book.title.split()), book.series()
    elif kind == "calibre":
        require_calibre(Path(name).suffix)
    digest = file_sha256(upload)
    with open_db(settings.db_path) as conn:
        volumes = repo.list_volumes(conn)
    shelf = list(dict.fromkeys(v.series_name for v in volumes))
    guess = guess_place(title, name, collection, shelf)
    same = next((v for v in volumes if v.source_sha256 == digest), None)

    incoming_id = secrets.token_hex(16)
    folder = _root(settings) / incoming_id
    folder.mkdir(mode=0o700, parents=True)
    try:
        os.replace(upload, folder / "book")
        about = {"name": name, "sha256": digest}
        (folder / "about.json").write_text(json.dumps(about), encoding="utf-8")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return Incoming(
        id=incoming_id,
        name=name,
        kind=kind,
        title=title,
        series=guess.series,
        known_series=guess.known,
        volume=guess.volume,
        same_book=None
        if same is None
        else SameBook(volume_id=same.id, series_name=same.series_name, ordinal=same.ordinal),
        language_warning=warning,
        has_cover=kind == "epub" and has_cover(folder / "book", digest),
    )


def incoming_cover(settings: Settings, incoming_id: str) -> tuple[bytes, str] | None:
    folder = _folder(settings, incoming_id)
    return read_cover(folder / "book", _about(folder)["sha256"])


def import_incoming(
    settings: Settings,
    incoming_id: str,
    *,
    series: str = "",
    volume: int | None = None,
    title: str | None = None,
    encoding: str | None = None,
    source_lang: SourceLang | None = None,
) -> Imported:
    """Import a waiting book as the reader left it. One that fails keeps waiting."""
    folder = _folder(settings, incoming_id)
    os.utime(folder)  # another window that starts now must not sweep it away meanwhile
    done = import_book(
        settings,
        folder / "book",
        series=series,
        volume=volume,
        title=title,
        encoding=encoding,
        source_name=_about(folder)["name"],
        source_lang=source_lang,
    )
    shutil.rmtree(folder, ignore_errors=True)
    return done


def drop_incoming(settings: Settings, incoming_id: str) -> None:
    """Forget a waiting book; one that is gone already is fine."""
    if _ID.fullmatch(incoming_id):
        shutil.rmtree(_root(settings) / incoming_id, ignore_errors=True)


def sweep_incoming(settings: Settings, *, older_than_s: float = KEEP_S) -> int:
    """Remove books left waiting (the app was closed); returns how many. Copies a killed upload or
    import left half made go too."""
    # Only names our ``mkstemp`` calls give (eight random characters; until 0.6.2 after the first
    # 16 digits of the book's checksum): the folder may hold files of the user's own.
    halves = [
        *settings.data_dir.glob("tmp????????.upload"),
        *settings.books_dir.glob(".import-????????.part"),
        *settings.books_dir.glob(f".{'[0-9a-f]' * 16}-????????.part"),
    ]
    for half in halves:
        with contextlib.suppress(OSError):  # another process was faster, or still has it open
            if time.time() - half.stat().st_mtime > older_than_s:
                half.unlink()
    swept = 0
    try:
        folders = [f for f in _root(settings).iterdir() if _ID.fullmatch(f.name)]
    except OSError:  # no folder yet
        return 0
    for folder in folders:
        try:
            old = time.time() - folder.stat().st_mtime > older_than_s
        except OSError:
            continue  # another process was faster
        if old:
            shutil.rmtree(folder, ignore_errors=True)
            swept += 1
    if swept:
        logger.info("removed %d books that waited to be imported for too long", swept)
    return swept


def _about(folder: Path) -> dict[str, str]:
    found: dict[str, str] = json.loads((folder / "about.json").read_text(encoding="utf-8"))
    return found
