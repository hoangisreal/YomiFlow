"""Add a book to the library: convert, clean, segment and store it.

``export.py`` runs the same preparation (cleanup, then segmentation) to find every block again by
(document, index) and hash: a step added here must be added there.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book
from yomiflow.content.epub.markup import XHTML
from yomiflow.content.formats.errors import FormatError
from yomiflow.content.segment.structure import (
    PIPELINE_VERSION,
    SESSION_TOKEN_CAP,
    Chapter,
    CoverageGap,
    Segment,
    coverage_gaps,
    segment_book,
)
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import AlreadyImportedError, VolumeTakenError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang, detect
from yomiflow.usecases.library.numbers import take_number

logger = logging.getLogger(__name__)


def warn_if_guessed(name: str, encoding: str | None, guessed: bool) -> None:
    if guessed:
        # A wrong guess still decodes: the only sign is odd letters, so say which code page.
        logger.warning(
            "%s: đoán bảng mã %s; nếu chữ hiển thị sai, hãy nhập lại với "
            "--encoding (ví dụ cp1258 cho tiếng Việt, cp1252 cho văn bản phương Tây)",
            name,
            encoding,
        )


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def source_file(source_path: str, books_dir: Path | None) -> Path:
    """The library's copy of a volume's EPUB, wherever the data folder lives now.

    ``volume.source_path`` is absolute as written at import; after the data folder moved (new
    disk, synced folder, renamed user) the same file name is looked up in today's books folder.
    """
    stored = Path(source_path)
    if books_dir is not None and not stored.is_file():
        moved = books_dir / stored.name
        if moved.is_file():
            return moved
    return stored


@dataclass
class PreparedImport:
    src: Path  # what ``stored`` is a copy of; there until the import ends
    stored: Path
    digest: str
    title: str
    chapters: list[Chapter]
    gaps: list[CoverageGap]
    fresh: bool = False  # this import copied ``stored`` into the library (not there before)
    lang: SourceLang = "en"


@contextlib.contextmanager
def drop_copy_on_error(conn: sqlite3.Connection, prep: PreparedImport) -> Iterator[None]:
    """A failed import must not leave its copy in books/ (release audit): remove the file it
    copied there, unless a volume uses it after all."""
    try:
        yield
    except BaseException:
        if prep.fresh:
            try:
                # Under the write lock, as store_volume: another import of the same book has
                # its volume by now, or will find the file gone.
                with transaction(conn):
                    if not repo.source_in_use(conn, str(prep.stored.resolve())):
                        prep.stored.unlink(missing_ok=True)
            except (sqlite3.Error, OSError) as exc:  # the import's own error says more
                logger.warning("chưa xóa được %s: %s", prep.stored, exc)
        raise


def _copy_atomic(src: Path, dest: Path) -> None:
    """Copy under a temporary name, then rename: a crash never leaves a partial ``dest``."""
    fd, tmp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.stem}-", suffix=".part")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


SAMPLE_CHARS = 50_000


def book_language(book: EpubBook) -> SourceLang:
    """The source language of a (cleaned) book: its ``dc:language`` checked against its text."""
    labels = book.metadata("language")
    parts: list[str] = []
    size = 0
    for item in book.spine_documents():
        body = book.document(item.path).getroot().find(f"{XHTML}body")
        if body is None:
            continue
        text = "".join(str(t) for t in body.itertext())
        parts.append(text)
        size += len(text)
        if size >= SAMPLE_CHARS:
            break
    return detect(labels[0] if labels else None, "".join(parts)[:SAMPLE_CHARS])


def prepare_import(
    src: Path,
    books_dir: Path,
    session_cap: int,
    *,
    source_digest: str | None = None,
    lang: SourceLang | None = None,
    name: str | None = None,
) -> PreparedImport:
    """Copy the EPUB into the library and segment it (no database writes).

    ``lang`` None: detected from the book (ADR-0018). ``name``: the user's file, for errors.

    ``source_digest`` identifies a converted book by the file the user gave (the duplicate
    check); the stored EPUB is still named by its own bytes, so a different encoding or title
    never reuses a stale conversion.
    """
    own = file_sha256(src)
    digest = source_digest or own
    books_dir.mkdir(parents=True, exist_ok=True)
    stored = books_dir / f"{own[:16]}.epub"
    fresh = not stored.exists()
    if fresh or file_sha256(stored) != own:  # missing, or cut short by a crash
        _copy_atomic(src, stored)
    try:
        book = EpubBook.open(stored, name=name)
        clean_book(book)
        if lang is None:
            lang = book_language(book)
        chapters = segment_book(book, cap=session_cap, lang=lang)
        gaps = coverage_gaps(book, chapters)
    except BaseException:
        if fresh:  # an unreadable book is not kept
            stored.unlink(missing_ok=True)
        raise
    for gap in gaps:
        if not gap.total:
            logger.warning("%s: chương này thiếu hoặc không đọc được trong tệp sách", gap.doc_path)
            continue
        logger.warning(
            "%s: %d trên %d chữ nằm ngoài mọi đoạn và sẽ không được dịch",
            gap.doc_path,
            gap.missing,
            gap.total,
        )
    return PreparedImport(src, stored, digest, book.title, chapters, gaps, fresh, lang)


def store_volume(
    conn: sqlite3.Connection, prep: PreparedImport, *, series_id: int, ordinal: int, title: str
) -> tuple[int, list[tuple[Segment, int]]]:
    """Write volume, chapters, scenes, segments; caller holds the transaction.

    Returns the volume id and each segment with its new row id, in book order.
    """
    if not prep.stored.is_file():  # another import of the same book failed, and took its copy
        _copy_atomic(prep.src, prep.stored)
    vol_id = repo.create_volume(
        conn,
        series_id=series_id,
        ordinal=ordinal,
        title=title,
        source_path=str(prep.stored.resolve()),
        source_sha256=prep.digest,
        pipeline_version=PIPELINE_VERSION,
    )
    if prep.lang != "en":
        # English stays the absence of a record, as for every volume made before.
        repo.set_source_lang(conn, vol_id, prep.lang)
    rows: list[tuple[Segment, int]] = []
    for ch_no, ch in enumerate(prep.chapters, start=1):
        ch_id = repo.add_chapter(
            conn,
            volume_id=vol_id,
            ordinal=ch_no,
            doc_path=ch.doc_path,
            title=ch.title,
            token_estimate=ch.tokens,
        )
        seg_no = 0
        for sc_no, scene in enumerate(ch.scenes, start=1):
            sc_id = repo.add_scene(
                conn, chapter_id=ch_id, ordinal=sc_no, token_estimate=scene.tokens
            )
            for seg in scene.segments:
                seg_no += 1
                seg_id = repo.add_segment(
                    conn,
                    volume_id=vol_id,
                    chapter_id=ch_id,
                    scene_id=sc_id,
                    ordinal=seg_no,
                    doc_path=seg.doc_path,
                    doc_index=seg.index,
                    kind=seg.kind,
                    source_text=seg.text,
                    plain_text=seg.skeleton.plain,
                    source_hash=seg.hash,
                )
                for u in seg.utterances:
                    repo.add_utterance(
                        conn, segment_id=seg_id, idx=u.index, kind=u.kind, text=u.text
                    )
                rows.append((seg, seg_id))
    repo.add_event(
        conn,
        volume_id=vol_id,
        kind="import",
        payload={
            "chapters": len(prep.chapters),
            "segments": sum(len(c.segments) for c in prep.chapters),
        },
    )
    if prep.gaps:
        repo.add_event(
            conn,
            volume_id=vol_id,
            kind="coverage",
            payload={
                "documents": [
                    {"doc": g.doc_path, "missing": g.missing, "total": g.total} for g in prep.gaps
                ]
            },
        )
    return vol_id, rows


_VOL_SUFFIX = re.compile(
    r"(?:\s*[-\u2013\u2014:,]\s*|\s+)(?:\(?\s*(?:vol(?:ume)?\.?|book|tập)\s*\d+\s*\)?|#\d+)\s*$",
    re.IGNORECASE,
)


MAX_VOLUME = 9999
# "Vol. 3", "Volume 03", "v12" (file names), "Book 2", "Tập 4", "#7": a word of its own, then
# the number; 0 is never a volume number.
VOL_NUMBER = re.compile(
    r"(?<![^\W_])(?:vol(?:ume)?|book|tập|v|#)[\s._-]*0*([1-9]\d{0,3})(?!\d)", re.IGNORECASE
)


def guess_volume_number(text: str) -> int | None:
    """The volume number a book's title or file name states, if any."""
    m = VOL_NUMBER.search(text)
    return int(m.group(1)) if m else None


def infer_series_name(title: str, *, fallback: str = "Không tên") -> str:
    """Derive a clean series name from an EPUB title when the user left the series field blank."""
    clean = " ".join(title.split())
    stripped = _VOL_SUFFIX.sub("", clean).strip(" -\u2013\u2014:,")
    return stripped or clean or fallback


def import_epub(
    conn: sqlite3.Connection,
    src: Path,
    *,
    books_dir: Path,
    series: str = "",
    volume: int | None = None,
    title: str | None = None,
    session_cap: int = SESSION_TOKEN_CAP,
    force: bool = False,
    encoding: str | None = None,
    source_name: str | None = None,
    source_lang: SourceLang | None = None,
) -> int:
    """Copy the book into the library, segment it and store its structure. Returns volume id.

    ``source_lang`` None: English or Japanese as the book says (ADR-0018).

    TXT and (with Calibre) MOBI/AZW3/DOCX/FB2 are turned into an EPUB first (``formats``); the
    generated EPUB is what the library keeps, so export and re-import work as for any EPUB.
    """
    from yomiflow.content.formats import ensure_epub

    if volume is not None and not 1 <= volume <= MAX_VOLUME:
        raise coded(
            ValueError(f"số tập phải từ 1 đến {MAX_VOLUME}, không phải {volume}"),
            "volume_out_of_range",
            volume=volume,
            max=MAX_VOLUME,
        )
    with tempfile.TemporaryDirectory(prefix="yomiflow-import-") as work:
        # A converted book has no title of its own: use the name the user knows it by (an
        # upload's temp file has a random one).
        name_title = Path(source_name).stem if source_name else None
        converted = ensure_epub(
            src, Path(work), encoding=encoding, title=title or name_title, name=source_name
        )
        if converted.kind != "epub":
            logger.info(
                "converted %s (%s, encoding %s, %s chapters) to EPUB",
                src.name,
                converted.kind,
                converted.encoding,
                converted.chapters,
            )
        warn_if_guessed(source_name or src.name, converted.encoding, converted.guessed_encoding)
        prep = prepare_import(
            converted.path,
            books_dir,
            session_cap,
            source_digest=converted.source_sha256,
            lang=source_lang,
            name=source_name or src.name,
        )
        with drop_copy_on_error(conn, prep):
            return _import_prepared(
                conn,
                prep,
                name=source_name or src.name,
                series=series,
                volume=volume,
                title=title,
                force=force,
            )


def _import_prepared(
    conn: sqlite3.Connection,
    prep: PreparedImport,
    *,
    name: str,
    series: str,
    volume: int | None,
    title: str | None,
    force: bool,
) -> int:
    if not any(ch.segments for ch in prep.chapters):
        # An image-only book (art book, scanned manga) has nothing for the pipeline to do.
        raise coded(
            FormatError(f"{name}: không có chữ để dịch (sách chỉ có ảnh?)"), "no_text", name=name
        )
    series_name = series.strip() or infer_series_name(title or prep.title)
    series_id = repo.get_or_create_series(conn, name=series_name)
    with transaction(conn):
        same = [
            v
            for v in repo.list_volumes(conn, series_id=series_id)
            if v.source_sha256 == prep.digest
        ]
        if same and not force:
            # No CLI flags here: the app shows this text too, and has neither reimport nor
            # force (the CLI adds them).
            raise coded(
                AlreadyImportedError(
                    f"sách này đã có trong thư viện: tập {same[0].id} (T{same[0].ordinal}) "
                    f"của bộ {series_name!r}",
                    same[0].id,
                ),
                "already_imported",
                volume=same[0].id,
                ordinal=same[0].ordinal,
            )
        # Inside the write lock: two imports cannot pick the same number.
        taken = {v.ordinal for v in repo.list_volumes(conn, series_id=series_id)}
        if volume is None:
            # The number the book states (title, then file name), unless the series has it.
            guess = guess_volume_number(title or prep.title) or guess_volume_number(Path(name).stem)
            volume = (
                guess if guess is not None and guess not in taken else 1 + max(taken, default=0)
            )
        elif volume in taken:
            raise coded(
                VolumeTakenError(f"bộ {series_name!r} đã có tập {volume}; chọn số tập khác"),
                "volume_taken",
                volume=volume,
                series=series_name,
            )
        take_number(conn, series_id=series_id, ordinal=volume)
        vol_id, _rows = store_volume(
            conn, prep, series_id=series_id, ordinal=volume, title=title or prep.title
        )
        # With the volume or not at all: nothing would put the hand edits back later.
        locked = repo.apply_overrides(conn, volume_id=vol_id)
    if locked:
        logger.info("reused %d hand-edited segments from earlier volumes", locked)
    return vol_id
