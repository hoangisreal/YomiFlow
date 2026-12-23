"""Import an EPUB into the store and export the Vietnamese EPUB.

Import and export run the same deterministic preparation (span cleanup → segmentation), so export
finds every block again by (document, index) and checks it by source hash before patching it.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import unquote

from lxml import etree
from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.epub.bilingual import add_source_copies, drop_untranslated_runs, pair_block
from yomiflow.content.epub.book import NS, XHTML, EpubBook, resolve_href, text_of, validate_epub
from yomiflow.content.epub.css import clean_book, make_horizontal
from yomiflow.content.epub.fonts import FontReport, fix_fonts
from yomiflow.content.epub.footnotes import FootnoteWriter
from yomiflow.content.epub.style import ExportStyle, StyleReport, apply_export_style
from yomiflow.content.formats.errors import FormatError
from yomiflow.content.segment.placeholder import (
    PlaceholderError,
    Skeleton,
    apply_translation,
    from_searchable,
    local_name,
    skeleton_from_text,
    to_searchable,
    unescape,
)
from yomiflow.content.segment.structure import (
    LINE_CUTS_VERSION,
    LOOSE_BLOCKS_VERSION,
    PIPELINE_VERSION,
    SESSION_TOKEN_CAP,
    Chapter,
    CoverageGap,
    Segment,
    coverage_gaps,
    segment_book,
    vietnamese_marks,
)
from yomiflow.engines.lines import check_line, strip_note_codes, translator_note_of
from yomiflow.engines.translate import prompt
from yomiflow.engines.translate.parse import polish
from yomiflow.infra.llm.cli import resolve_argv
from yomiflow.infra.llm.errors import FatalProviderError
from yomiflow.infra.llm.keys import scrubbed_env
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import transaction
from yomiflow.infra.store.errors import AlreadyImportedError, VolumeTakenError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang, detect

logger = logging.getLogger(__name__)

# A TOC label may match a short translated paragraph (a styled title) by exact text.
TOC_TITLE_MAX = 80


def _warn_if_guessed(name: str, encoding: str | None, guessed: bool) -> None:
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
class _Prepared:
    stored: Path
    digest: str
    title: str
    chapters: list[Chapter]
    gaps: list[CoverageGap]
    fresh: bool = False  # this import copied ``stored`` into the library (not there before)
    lang: SourceLang = "en"


@contextlib.contextmanager
def _drop_copy_on_error(conn: sqlite3.Connection, prep: _Prepared) -> Iterator[None]:
    """A failed import must not leave its copy in books/ (release audit): remove the file it
    copied there, unless a volume uses it after all."""
    try:
        yield
    except BaseException:
        if prep.fresh and not repo.source_in_use(conn, str(prep.stored.resolve())):
            prep.stored.unlink(missing_ok=True)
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


def _prepare(
    src: Path,
    books_dir: Path,
    session_cap: int,
    *,
    source_digest: str | None = None,
    lang: SourceLang | None = None,
    name: str | None = None,
) -> _Prepared:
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
    return _Prepared(stored, digest, book.title, chapters, gaps, fresh, lang)


def _store_volume(
    conn: sqlite3.Connection, prep: _Prepared, *, series_id: int, ordinal: int, title: str
) -> tuple[int, list[tuple[Segment, int]]]:
    """Write volume, chapters, scenes, segments; caller holds the transaction.

    Returns the volume id and each segment with its new row id, in book order.
    """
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
_VOL_NUMBER = re.compile(
    r"(?<![^\W_])(?:vol(?:ume)?|book|tập|v|#)[\s._-]*0*([1-9]\d{0,3})(?!\d)", re.IGNORECASE
)


def guess_volume_number(text: str) -> int | None:
    """The volume number a book's title or file name states, if any."""
    m = _VOL_NUMBER.search(text)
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
        _warn_if_guessed(source_name or src.name, converted.encoding, converted.guessed_encoding)
        prep = _prepare(
            converted.path,
            books_dir,
            session_cap,
            source_digest=converted.source_sha256,
            lang=source_lang,
            name=source_name or src.name,
        )
    with _drop_copy_on_error(conn, prep):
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
    prep: _Prepared,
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
        vol_id, _rows = _store_volume(
            conn, prep, series_id=series_id, ordinal=volume, title=title or prep.title
        )
    locked = repo.apply_overrides(conn, volume_id=vol_id)
    if locked:
        logger.info("reused %d hand-edited segments from earlier volumes", locked)
    return vol_id


class LostEdit(BaseModel):
    segment_id: int  # in the archived volume
    source: str
    text: str


# Share of the new book's paragraphs that must match the volume for a reimport to be taken as
# the same book (a fixed edition) rather than another one.
SAME_BOOK_SHARE = 0.5


class ReimportReport(BaseModel):
    volume_id: int
    archived_volume_id: int
    kept: int = 0  # translations carried to the new segmentation (locked ones included)
    locked_kept: int = 0
    locked_tag_mismatch: list[int] = Field(default_factory=list)  # new segment ids to fix by hand
    dropped: int = 0  # machine text whose placeholders no longer fit: retranslate
    lost: int = 0  # translated segments with no counterpart in the new segmentation
    untranslated: int = 0  # segments of the new volume without any translation
    locked_lost: list[LostEdit] = Field(default_factory=list)  # hand edits with no new home
    # New segment ids of hand edits placed on a repeated or moved paragraph: worth a look.
    locked_moved: list[int] = Field(default_factory=list)


_NOTE_NO = re.compile(r"⟦\s*\d+#")


def reimport_volume(
    conn: sqlite3.Connection,
    volume_id: int,
    src: Path | None,
    *,
    books_dir: Path,
    session_cap: int = SESSION_TOKEN_CAP,
    encoding: str | None = None,
    source_name: str | None = None,
    force: bool = False,
    source_lang: SourceLang | None = None,
) -> ReimportReport:
    """Re-segment a volume (its stored source, or a fixed book) and carry translations over.

    A new volume replaces the old one, which is archived untouched (ADR-0001).
    Segments match by (document, source hash), then by plain text, in book order.
    The volume keeps its source language unless ``source_lang`` changes it (ADR-0018).
    """
    repo.require_active(conn, volume_id)
    if src is None and encoding:
        # The library keeps an EPUB, already decoded: only the TXT itself can be read again.
        raise ValueError(
            "--encoding chỉ dùng được khi đưa lại tệp TXT: reimport <id> <tệp.txt> --encoding <tên>"
        )
    old_vol = repo.get_volume(conn, volume_id)
    lang: SourceLang = source_lang or ("ja" if old_vol.source_lang == "ja" else "en")
    if src is None:
        # The stored source is always the EPUB the library keeps; the volume keeps the digest
        # of what the user imported (a TXT's), or that TXT could be imported again unnoticed.
        prep = _prepare(
            source_file(old_vol.source_path, books_dir),
            books_dir,
            session_cap,
            source_digest=old_vol.source_sha256,
            lang=lang,
        )
    else:
        from yomiflow.content.formats import ensure_epub

        with tempfile.TemporaryDirectory(prefix="yomiflow-import-") as work:
            converted = ensure_epub(src, Path(work), encoding=encoding, name=source_name)
            _warn_if_guessed(
                source_name or src.name, converted.encoding, converted.guessed_encoding
            )
            prep = _prepare(
                converted.path,
                books_dir,
                session_cap,
                source_digest=converted.source_sha256,
                lang=lang,
                name=source_name or src.name,
            )
    with _drop_copy_on_error(conn, prep):
        return _reimport_prepared(conn, volume_id, prep, src=src, force=force)


def _in_same_order(old: list[str], new: list[str]) -> list[tuple[int, int]]:
    """Positions (old, new) of the equal lines that stand in the same order in both lists, so
    the neighbours of a repeated line tell which copy it is."""
    # Equal ends are most of an edition; the matcher is slow on many equal lines.
    head = tail = 0
    while head < min(len(old), len(new)) and old[head] == new[head]:
        head += 1
    while tail < min(len(old), len(new)) - head and old[-1 - tail] == new[-1 - tail]:
        tail += 1
    pairs = [(i, i) for i in range(head)]
    pairs += [(len(old) - i, len(new) - i) for i in range(1, tail + 1)]
    a, b = old[head : len(old) - tail], new[head : len(new) - tail]
    for block in SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks():
        pairs += [(head + block.a + k, head + block.b + k) for k in range(block.size)]
    return pairs


def _reimport_prepared(
    conn: sqlite3.Connection, volume_id: int, prep: _Prepared, *, src: Path | None, force: bool
) -> ReimportReport:
    # Everything below is one write transaction, reads included: a double submit or a job
    # writing to the old volume meanwhile cannot slip between the check and the copy.
    with transaction(conn):
        repo.require_active(conn, volume_id)
        old = repo.get_volume(conn, volume_id)
        old_segs = repo.list_segments(conn, volume_id=volume_id)
        old_trs = repo.get_translations(conn, [s.id for s in old_segs])
        by_hash: dict[tuple[str, str], deque[repo.SegmentRow]] = defaultdict(deque)
        by_text: dict[str, deque[repo.SegmentRow]] = defaultdict(deque)
        for s in old_segs:
            by_hash[(s.doc_path, s.source_hash)].append(s)
            by_text[s.plain_text].append(s)
        used: set[int] = set()
        new_segs = [seg for ch in prep.chapters for seg in ch.segments]
        matched = sum(
            1
            for seg in new_segs
            if by_hash[(seg.doc_path, seg.hash)] or by_text[seg.skeleton.plain]
        )
        # The volume's own file is the same book whatever share matches: newer rules can cut one
        # giant segment into more pieces than the volume has other lines.
        same_file = prep.digest == old.source_sha256
        other_book = bool(old_segs) and not same_file and matched < len(new_segs) * SAME_BOOK_SHARE
        if other_book and not force:
            # A fixed edition shares most paragraphs; another volume of the series shares almost
            # none and would silently replace this one (test report 2026-12-15).
            raise coded(
                ValueError(
                    f"{src.name if src else 'tệp nguồn'} có vẻ là sách khác: chỉ {matched}/"
                    f"{len(new_segs)} đoạn khớp với tập {volume_id}; hãy nhập thành tập mới "
                    "(dòng lệnh: --force để vẫn thay tập này)"
                ),
                "reimport_other_book",
                matched=matched,
                total=len(new_segs),
                volume=volume_id,
            )

        def take(
            queue: deque[repo.SegmentRow], where: Callable[[repo.SegmentRow], int], at: int
        ) -> tuple[repo.SegmentRow | None, bool]:
            """The free old segment nearest the new one (a repeated paragraph has several), and
            whether there was a choice to make."""
            free = [s for s in queue if s.id not in used]
            if not free:
                return None, False
            s = min(free, key=lambda s: abs(where(s) - at))  # ties: the earliest, as before
            used.add(s.id)
            return s, len(free) > 1

        repo.archive_volume(conn, volume_id)
        new_id, rows = _store_volume(
            conn,
            prep,
            series_id=old.series_id,
            ordinal=old.ordinal,
            # Another book brings its own title; a fixed edition keeps the one the user knows.
            title=prep.title if other_book and prep.title else old.title,
        )
        report = ReimportReport(volume_id=new_id, archived_volume_id=volume_id)
        new_ordinal = {r.id: r.ordinal for r in repo.list_segments(conn, volume_id=new_id)}
        # Volume-wide reading order: a segment's ordinal counts within its chapter only, and the
        # text fallback pairs lines across chapters.
        old_pos = {s.id: i for i, s in enumerate(old_segs)}

        def volume_pos(s: repo.SegmentRow) -> int:
            return old_pos[s.id]

        # Lines that kept their order first, so their neighbours tell repeated ones apart: with
        # a paragraph added above, the nearest "No." is the next one, and two swapped places.
        same_doc: dict[int, repo.SegmentRow] = {}
        for doc in {seg.doc_path for seg, _id in rows}:
            was = [s for s in old_segs if s.doc_path == doc]
            now = [(pos, seg.hash) for pos, (seg, _id) in enumerate(rows) if seg.doc_path == doc]
            for i, k in _in_same_order([s.source_hash for s in was], [h for _pos, h in now]):
                same_doc[now[k][0]] = was[i]
        used.update(s.id for s in same_doc.values())
        # Then the lines of renamed or split documents, by text over the whole volume.
        left = [s for s in old_segs if s.id not in used]
        rest = [(pos, seg.skeleton.plain) for pos, (seg, _id) in enumerate(rows)]
        rest = [(pos, text) for pos, text in rest if pos not in same_doc]
        pairs = _in_same_order([s.plain_text for s in left], [text for _pos, text in rest])
        same_text = {rest[k][0]: left[i] for i, k in pairs}
        used.update(s.id for s in same_text.values())

        for pos, (seg, seg_id) in enumerate(rows):
            queue = by_hash[(seg.doc_path, seg.hash)]
            match, choice = same_doc.get(pos), len(queue) > 1
            if match is None and pos not in same_text:
                match, choice = take(queue, _doc_index, seg.index)
            # A paragraph that changed document, or one of several repeats that shifted, may
            # sit somewhere else now: a hand edit landing there is listed for a look.
            moved = choice and match is not None and match.doc_index != seg.index
            if match is None:
                copies = by_text[seg.skeleton.plain]
                match, choice = same_text.get(pos), len(copies) > 1
                if match is None:
                    match, choice = take(copies, volume_pos, pos)
                moved = match is not None and (choice or match.doc_path != seg.doc_path)
            tr = old_trs.get(match.id) if match is not None else None
            if match is None or tr is None:
                continue
            fits = check_line(seg.text, tr.text) is None
            if not fits and not tr.human_locked:
                report.dropped += 1  # machine text: retranslate rather than ship broken tags
                continue
            notes = _NOTE_NO.sub(f"⟦{new_ordinal[seg_id]}#", tr.notes)
            if tr.raw_text is not None and check_line(seg.text, tr.raw_text) is not None:
                # Rules start from raw_text: it must fit the new markup as well as text does.
                tr = tr.model_copy(update={"raw_text": None})
            repo.carry_translation(conn, segment_id=seg_id, tr=tr, notes=notes)
            repo.carry_dismissals(conn, from_segment=match.id, to_segment=seg_id, text=tr.text)
            report.kept += 1
            if tr.human_locked:
                report.locked_kept += 1
                if not fits:
                    report.locked_tag_mismatch.append(seg_id)
                if moved:
                    report.locked_moved.append(seg_id)
        unmatched = [s for s in old_segs if s.id in old_trs and s.id not in used]
        report.lost = len(unmatched)
        # A hand edit whose source paragraph changed has nowhere to go: list it, never drop it
        # silently (it stays readable in the archived volume).
        report.locked_lost = [
            LostEdit(segment_id=s.id, source=s.plain_text[:200], text=old_trs[s.id].text)
            for s in unmatched
            if old_trs[s.id].human_locked
        ]
        repo.move_costs(conn, from_volume=volume_id, to_volume=new_id)
        if old.source_lang == prep.lang:
            # Switching source language requires a fresh Phase 1 run (ADR-0018).
            _carry_phase1(conn, volume_id, new_id)
        repo.apply_overrides(conn, volume_id=new_id)  # before the turns: they replay this text
        _rebuild_turns(conn, new_id)
        segs = repo.list_segments(conn, volume_id=new_id)
        report.untranslated = len(segs) - len(repo.get_translations(conn, [s.id for s in segs]))
        status = old.status
        if segs and not report.untranslated:
            status = "translated"
        elif status == "translated":
            status = "translating"  # lines to translate again: "translated" would hide them
        repo.set_volume_status(conn, new_id, status)
        repo.add_event(conn, volume_id=new_id, kind="reimport", payload=report.model_dump())
        repo.add_event(conn, volume_id=volume_id, kind="replaced", payload={"by": new_id})
    return report


def _doc_index(s: repo.SegmentRow) -> int:
    return s.doc_index


def _carry_phase1(conn: sqlite3.Connection, old_id: int, new_id: int) -> None:
    """Reading ahead and its review follow a reimport: the series notebook did not change, so
    the new volume must not pay for Phase 1 again nor ask for approval again. Map checkpoints
    follow only chapters whose text is unchanged (a rerun maps the others again)."""

    def chapters(vol: int) -> dict[tuple[int, tuple[str, ...]], int]:
        return {
            (
                c.ordinal,
                tuple(s.source_hash for s in repo.list_segments(conn, chapter_id=c.id)),
            ): c.id
            for c in repo.list_chapters(conn, vol)
        }

    new = chapters(new_id)
    same = {old: new[key] for key, old in chapters(old_id).items() if key in new}
    repo.carry_prescan(conn, from_volume=old_id, to_volume=new_id, chapters=same)
    # The carried text is as old as before: scenes waiting for a notebook change still wait.
    repo.note_bible_change(conn, new_id, repo.pending_bible_changes(conn, old_id))
    done = repo.latest_event(conn, volume_id=old_id, kind="prescan.done")
    if done is None:
        return
    approved = repo.bible_approved(conn, old_id)
    repo.add_event(conn, volume_id=new_id, kind="prescan.done", payload=done)
    if approved:
        repo.add_event(conn, volume_id=new_id, kind="bible.approved", payload={})


def _rebuild_turns(conn: sqlite3.Connection, volume_id: int) -> None:
    """Stored session turns for scenes that are fully translated, as the engine writes them.

    Without them the engine would translate those scenes again on the next run.
    """
    for ch in repo.list_chapters(conn, volume_id):
        for sc in repo.list_scenes(conn, ch.id):
            segs = repo.list_segments(conn, scene_id=sc.id)
            trs = repo.get_translations(conn, [s.id for s in segs])
            if not segs or len(trs) != len(segs):
                continue
            need = [s for s in segs if not trs[s.id].human_locked]
            utts = repo.list_utterances(conn, [s.id for s in need])
            ordinal = {s.id: s.ordinal for s in need}
            utt_ids = [
                f"{ordinal[u.segment_id]}#{u.idx}" + ("(nghĩ)" if u.kind == "thought" else "")
                for u in utts
            ]
            request = prompt.scene_request(sc.ordinal, [s.ordinal for s in need], utt_ids)
            # base_text: the replayed answer is the model's own (pre-rules) text, as the engine
            # stores it; rule output replayed as its words would be rewritten twice later.
            response = "\n".join(
                f"[{s.ordinal}] {trs[s.id].base_text}"
                + (f" {trs[s.id].notes}" if trs[s.id].notes else "")
                for s in segs
            )
            repo.put_scene_turn(
                conn,
                scene_id=sc.id,
                request=request,
                response=response,
                snapshot_hash="reimport",
                model=next((trs[s.id].model for s in segs if trs[s.id].model), "") or "",
            )


class ExportReport(BaseModel):
    output: str
    applied: int = 0
    untranslated: int = 0
    # Of those, lines past the length limit in a volume imported before such text was cut
    # (LINE_CUTS_VERSION): they tend to fail on every run until a reimport cuts them.
    long_untranslated: int = 0
    # Lines of the same kind that are translated: a reimport cuts them, so they are paid for again.
    long_translated: int = 0
    failed: list[str] = Field(default_factory=list)
    mismatched: int = 0
    fonts: dict[str, list[str]] = Field(default_factory=dict)
    validation_warnings: list[str] = Field(default_factory=list)
    epubcheck: str | None = None
    pipeline: int = PIPELINE_VERSION
    imported_pipeline: int = PIPELINE_VERSION
    pipeline_stale: bool = False  # imported by another pipeline: reimport before trusting export
    stale: int = 0  # applied segments still holding text from before a failed re-translation
    dry_run: int = 0  # written with a --dry-run's echo (English source): not counted as applied
    translator_notes: int = 0  # footnotes written (0 while the series has notes off, ADR-0019)
    bilingual: bool = False  # English original kept above each translated body paragraph
    bilingual_pairs: int = 0  # paragraphs shown in both languages
    style: StyleReport | None = None  # embedded font / typography applied on export (ADR-0022)


_TAGS = re.compile(r"<\s*/?\s*t(\d+)\s*/?\s*>")
_BCP47 = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")


def _plain(text: str, skeleton: Skeleton) -> str:
    """Placeholder text as a one-line label: a line break reads as a space, any other tag as
    nothing (a drop cap or a note reference must not open a gap inside a word)."""

    def gap(m: re.Match[str]) -> str:
        tok = skeleton.tokens.get(int(m.group(1)))
        return " " if tok is not None and local_name(tok.template) == "br" else ""

    return unescape(" ".join(_TAGS.sub(gap, text).split()))


def _fold(text: str) -> str:
    """Letters and digits only: a TOC label and its headings differ in punctuation and case."""
    return "".join(c for c in text.casefold() if c.isalnum())


@dataclass(slots=True)
class _Title:
    """A heading, or a short paragraph that may be a styled chapter title."""

    folded: str
    vi: str | None = None  # None: left in English


def _joined_title(label: str, titles: list[_Title], start: int) -> str | None:
    """Vietnamese for a label made of consecutive titles ("Chapter 1: The Start" over an h1 and
    an h2), or None. The run at or after ``start`` (the heading the entry points to) wins; one
    part still in English keeps the whole label as it is, rather than half of it."""
    want = _fold(label)
    if start < len(titles) and titles[start].folded == want:
        return None  # one heading is the whole label
    for i in [*range(start, len(titles)), *range(start)]:
        got = ""
        for j in range(i, len(titles)):
            piece = titles[j].folded
            if not piece or not want.startswith(piece, len(got)):
                break
            got += piece
            if got == want and j > i:
                return _join(label, titles[i : j + 1])
    return None


# What a label puts between two titles; any other mark there (a quote) belongs to a title.
_TITLE_SEPARATORS = frozenset(":-–—―.,·・|/")  # noqa: RUF001


def _join(label: str, parts: list[_Title]) -> str:
    """The parts' translations with the separators ``label`` has between their sources."""
    out = ""
    pos = 0
    for part in parts:
        if part.vi is None:
            return label
        begin = pos
        while not _fold(label[pos]):
            pos += 1
        if out:
            gap = "".join(c for c in label[begin:pos] if c.isspace() or c in _TITLE_SEPARATORS)
            mark = gap.strip()
            out += gap if mark and not out.endswith(mark) else " "
        out += part.vi
        left = len(part.folded)
        while left > 0:  # past this part's letters in the label
            left -= len(_fold(label[pos]))
            pos += 1
    return " ".join(out.split())


def _source_segments(
    vol: repo.VolumeRow, rows: list[repo.SegmentRow], lang: SourceLang, books_dir: Path | None
) -> tuple[EpubBook, list[Chapter], set[int] | None]:
    """The source book, cleaned and segmented to match the volume's stored segments.

    A volume imported before LINE_CUTS_VERSION may hold a giant segment that is cut now, and one
    from before LOOSE_BLOCKS_VERSION lacks lines that move the ones below them. Their
    translation is paid for, so when the older rules match the stored rows better they are used
    and the user need not reimport. The last item is None when the current rules are used, else
    the ids of the rows a reimport would cut (maybe none).
    """
    stored = {(r.doc_path, r.doc_index): r.source_hash for r in rows}

    def segmented(
        *, line_cuts: bool = True, loose_blocks: bool = True
    ) -> tuple[EpubBook, list[Chapter], dict[tuple[str, int], str]]:
        book = EpubBook.open(source_file(vol.source_path, books_dir))
        clean_book(book)
        chapters = segment_book(book, lang=lang, line_cuts=line_cuts, loose_blocks=loose_blocks)
        got = {(s.doc_path, s.index): s.hash for ch in chapters for s in ch.segments}
        return book, chapters, got

    book, chapters, got = segmented()
    now = {(doc, source_hash) for (doc, _index), source_hash in got.items()}
    misses = len(got.items() ^ stored.items())
    cut: set[int] | None = None
    for version, line_cuts in ((LOOSE_BLOCKS_VERSION, True), (LINE_CUTS_VERSION, False)):
        if not misses or vol.pipeline_version >= version:
            break
        old_book, old_chapters, old_got = segmented(line_cuts=line_cuts, loose_blocks=False)
        if (old_misses := len(old_got.items() ^ stored.items())) < misses:
            book, chapters, misses = old_book, old_chapters, old_misses
            cut = {r.id for r in rows if (r.doc_path, r.source_hash) not in now}
    return book, chapters, cut


def export_volume(
    conn: sqlite3.Connection,
    volume_id: int,
    out: Path,
    *,
    run_epubcheck: bool = True,
    title: str | None = None,
    books_dir: Path | None = None,
    bilingual: bool = False,
    style: ExportStyle | None = None,
    fonts_dir: Path | None = None,
    extra_env_names: Iterable[str] | None = None,
) -> ExportReport:
    """Write the Vietnamese EPUB; ``bilingual`` keeps each English body paragraph above its
    translation (`epub/bilingual.py`)."""
    vol = repo.get_volume(conn, volume_id)
    lang: SourceLang = "ja" if vol.source_lang == "ja" else "en"
    rows = repo.list_segments(conn, volume_id=volume_id)
    book, chapters, cut_rows = _source_segments(vol, rows, lang, books_dir)
    cut_now = cut_rows or set()
    raw_lang = next(iter(book.metadata("language")), "").strip().replace("_", "-")
    source_lang = raw_lang if _BCP47.fullmatch(raw_lang) else lang
    if source_lang.lower().startswith("vi"):
        source_lang = lang  # a mislabelled book: the copies are still in the volume's language
    toc_ids: dict[str, set[str]] = defaultdict(set)
    toc_labels: dict[str, set[str]] = defaultdict(set)
    if bilingual:
        for entry in book.toc():
            if entry.fragment:
                toc_ids[entry.path].add(unquote(entry.fragment))
            else:
                # Only whole-document entries match by text, and only inside their own file so a
                # title like "Wait" never suppresses prose with the same words elsewhere.
                toc_labels[entry.path].add(" ".join(entry.label.split()))
    # translated block → (document, source copy taken before translating it)
    sources: dict[etree._Element, tuple[str, etree._Element]] = {}
    paired: dict[etree._Element, tuple[str, etree._Element]] = {}
    # paired block → its sentence runs whose translation was applied (long paragraphs only)
    runs_done: dict[etree._Element, set[etree._Element]] = defaultdict(set)
    by_pos = {(r.doc_path, r.doc_index): r for r in rows}
    translations = repo.get_translations(conn, [r.id for r in rows])
    # Notes off: no writer, so the book is byte for byte what it was before the option.
    notes = FootnoteWriter(book) if load_bible(conn, vol.series_id).translator_notes else None
    report = ExportReport(
        output=str(out.resolve()),  # the web server resolves it against its own cwd
        imported_pipeline=vol.pipeline_version,
        pipeline_stale=vol.pipeline_version != PIPELINE_VERSION,
        bilingual=bilingual,
    )
    labels: dict[str, str] = {}  # heading text → Vietnamese (fallback for TOC entries)
    titles: dict[str, str] = {}  # short non-heading text → Vietnamese (last resort)
    # (document, fragment) → Vietnamese heading; None = claimed by a heading left in English
    anchors: dict[tuple[str, str], str | None] = {}
    # Per document: its headings and short paragraphs in order, and where each anchor's heading
    # stands among them, for TOC labels made of several titles.
    runs: dict[str, list[_Title]] = defaultdict(list)
    starts: dict[tuple[str, str], int] = {}
    seen: set[tuple[str, int]] = set()
    for ch in chapters:
        for seg in ch.segments:
            seen.add((seg.doc_path, seg.index))
            claimed: list[tuple[str, str]] = []
            if seg.kind == "heading":
                # Every heading claims its keys in document order, applied or not: a skipped
                # first heading must not hand its TOC entry to the next heading.
                keys = [(seg.doc_path, ""), *((seg.doc_path, f) for f in _ids_around(seg.element))]
                claimed = [k for k in keys if k not in anchors]
                anchors.update(dict.fromkeys(claimed))
                starts.update(dict.fromkeys(claimed, len(runs[seg.doc_path])))
            source_label = _plain(seg.text, seg.skeleton)
            # Prose stands in the list as an empty title, so no label is joined across it.
            is_title = seg.kind == "heading" or len(source_label) <= TOC_TITLE_MAX
            title_part = _Title(_fold(source_label) if is_title else "")
            runs[seg.doc_path].append(title_part)
            row = by_pos.get((seg.doc_path, seg.index))
            if row is None or row.source_hash != seg.hash:
                report.mismatched += 1
                continue
            tr = translations.get(row.id)
            if tr is None:
                report.untranslated += 1
                report.long_untranslated += row.id in cut_now
                continue
            if repo.is_dry_run(tr):
                # Echoed English (after rules and polish): never written into the book.
                report.dry_run += 1
                continue
            # v0.1.3's AI review could store note codes in the text; they never reach a book.
            vi_text = strip_note_codes(tr.text, row.source_text)
            report.long_translated += row.id in cut_now
            key = " ".join(seg.skeleton.plain.split())
            block = None
            if bilingual and seg.kind == "text" and key not in toc_labels[seg.doc_path]:
                # A paragraph that repeats a TOC label is a styled chapter title: one language.
                block = pair_block(seg.element, toc_ids[seg.doc_path])
                if block is not None and block not in sources:
                    # Before the first of its runs is translated: the untouched English block.
                    sources[block] = (seg.doc_path, copy.deepcopy(block))
            # A line you wrote is printed as you wrote it (ADR-0007): polish repairs model slips and
            # would split a word whose first letters you set in italics ("<t1>Kh</t1>ông").
            yours = tr.human_locked or tr.origin in ("human", "override")
            text = repo.nfc(vi_text) if yours else polish(row.source_text, vi_text)
            try:
                apply_translation(seg.element, seg.skeleton, text)
            except PlaceholderError as exc:
                report.failed.append(f"segment {row.id}: {exc}")
                continue
            if block is not None:
                paired[block] = sources[block]
                if block is not seg.element:
                    runs_done[block].add(seg.element)
            report.applied += 1
            report.stale += tr.flag == "stale"
            if notes is not None and (note := translator_note_of(tr.notes)) is not None:
                notes.add(seg.doc_path, seg.element, note)
            if seg.kind == "heading":
                vi = title_part.vi = _plain(vi_text, seg.skeleton)
                labels[key] = labels[source_label] = vi
                anchors.update(dict.fromkeys(claimed, vi))
            elif is_title:
                # Chapter titles styled as <p class="…"> instead of h1-h6: match by exact text.
                title_part.vi = _plain(vi_text, seg.skeleton)
                titles.setdefault(key, title_part.vi)
                titles.setdefault(source_label, title_part.vi)
    # Stored segments the current pipeline no longer produces would vanish from the book.
    report.mismatched += sum(1 for r in rows if (r.doc_path, r.doc_index) not in seen)
    if notes is not None:
        report.translator_notes = notes.finish()
    _translate_toc(book, anchors, {**titles, **labels}, runs, starts)
    fonts: FontReport = fix_fonts(book)
    report.fonts = {
        "removed": fonts.removed_families,
        "special_missing": list(fonts.special_missing),
    }
    if report.applied:
        # A book with no translated line (a dry run, nothing translated yet) is still the source.
        book.set_language("vi", source=lang)
        if lang == "ja":
            # Vietnamese reads left to right in horizontal lines (ADR-0018); convert marks
            # before adding bilingual source copies so kept Japanese text keeps its own marks.
            make_horizontal(book)
            vietnamese_marks(book)
    for block, done in runs_done.items():
        drop_untranslated_runs(block, paired[block][1], done)
    if paired:
        # After set_language, which would relabel the copies' source lang as Vietnamese.
        report.bilingual_pairs = add_source_copies(
            book, [(path, vi, en) for vi, (path, en) in paired.items()], source_lang=source_lang
        )
    if style is not None and not style.is_neutral():
        report.style = apply_export_style(book, style, fonts_dir=fonts_dir)
    # Its own identity, so reading apps and Calibre do not merge it with the English book;
    # uuid5 keeps it stable across exports (reading positions survive a re-export).
    # The bilingual book is another book again: both can sit in one Calibre library.
    seed = book.unique_identifier() or vol.source_sha256
    kind = "yomiflow-vi-bilingual:" if bilingual else "yomiflow-vi:"
    book.set_identifier(f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, kind + seed)}")
    if title and title.strip():
        book.set_title(title.strip())
    elif bilingual:
        base_title = book.title.strip()
        if base_title and "(song ngữ)" not in base_title.lower():
            book.set_title(f"{base_title} (song ngữ)")
    if vol.ordinal > 0:
        book.set_series(vol.series_name, vol.ordinal)
    out.parent.mkdir(parents=True, exist_ok=True)
    book.save(out)
    report.validation_warnings = validate_epub(out)
    if report.validation_warnings:
        logger.warning(
            "EPUB xuất ra có cảnh báo kiểm tra: %s", "; ".join(report.validation_warnings)
        )
    if cut_rows is not None and not report.mismatched:
        # Every segment found its place under the rules the volume was imported with: the export
        # is whole and the volume keeps its version, or the next one would look with the new cuts.
        report.pipeline_stale = False
        if report.long_untranslated:
            logger.warning(
                "%d đoạn quá dài chưa dịch được; nhập lại tập %d (reimport) để cắt ngắn chúng",
                report.long_untranslated,
                volume_id,
            )
    if report.mismatched:
        logger.warning("%d đoạn không còn khớp với EPUB gốc", report.mismatched)
    if report.pipeline_stale and not report.mismatched:
        # Every stored segment matched the current pipeline one to one: the stamp is proven.
        repo.set_volume_pipeline(conn, volume_id, PIPELINE_VERSION)
    elif report.pipeline_stale:
        logger.warning(
            "tập %d được nhập bằng pipeline %d, bản hiện tại là %d: hãy nhập lại",
            volume_id,
            vol.pipeline_version,
            PIPELINE_VERSION,
        )
    if run_epubcheck:
        report.epubcheck = _epubcheck(out, extra_env_names=extra_env_names)
    repo.add_event(conn, volume_id=volume_id, kind="export", payload=report.model_dump())
    return report


def _ids_around(el: etree._Element) -> list[str]:
    """Fragments that lead to a heading: its own id, its ancestors' and its descendants'."""
    found = [a.get("id") for a in [el, *el.iterancestors(), *el.iterdescendants()]]
    return [f for f in found if f]


def _translate_toc(
    book: EpubBook,
    anchors: dict[tuple[str, str], str | None],
    labels: dict[str, str],
    runs: dict[str, list[_Title]],
    starts: dict[tuple[str, str], int],
) -> None:
    """Rename nav/NCX entries by the heading(s) they point to; matching text is the fallback."""
    if not anchors and not labels:
        return

    def vi_for(base: str, href: str, label: str) -> str | None:
        target = (book.entry_name(resolve_href(base, href)), href.partition("#")[2])
        label = " ".join(label.split())
        joined = _joined_title(label, runs.get(target[0], []), starts.get(target, 0))
        return joined or anchors.get(target) or labels.get(label)  # None: text match

    for item in book.manifest.values():
        if "nav" in item.properties and book.has(item.path):
            root = book.document(item.path).getroot()
            for a in root.iter(f"{XHTML}a"):
                vi = vi_for(item.path, a.get("href") or "", text_of(a))
                if vi:
                    for child in list(a):
                        a.remove(child)
                    a.text = vi
        elif item.media_type == "application/x-dtbncx+xml" and book.has(item.path):
            root = book.document(item.path).getroot()
            for point in root.iter(f"{{{NS['ncx']}}}navPoint"):
                text_el = point.find("ncx:navLabel/ncx:text", NS)
                content = point.find("ncx:content", NS)
                if text_el is None or content is None:
                    continue
                vi = vi_for(item.path, content.get("src") or "", text_el.text or "")
                if vi:
                    text_el.text = vi


def _key_env_names(extra_env_names: Iterable[str] | None = None) -> set[str]:
    from yomiflow.infra.llm.profiles import PRESETS

    names = {p.api_key_env for p in PRESETS.values() if p.api_key_env}
    if extra_env_names:
        names.update(n for n in extra_env_names if n)
    return names


def _epubcheck(path: Path, *, extra_env_names: Iterable[str] | None = None) -> str | None:
    """Optional validation; only reports, never blocks the export."""
    exe = shutil.which("epubcheck")
    if exe is None:
        return None
    env = scrubbed_env(extra_names=_key_env_names(extra_env_names))  # no API keys needed
    try:
        argv = resolve_argv(
            [exe, "--quiet", str(path)],
            env.get("PATH"),
            windows=sys.platform == "win32",
            which=lambda name, **_k: name,
        )
    except (FatalProviderError, ValueError) as exc:
        return f"epubcheck skipped: {exc}"
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"epubcheck did not run: {exc}"
    return (done.stdout + done.stderr).strip()[-4000:] or "OK"


class Replacement(BaseModel):
    segment_id: int
    volume_id: int
    ordinal: int
    before: str
    after: str
    error: str | None = None  # why it cannot be applied (placeholders would break)


MAX_REPLACEMENTS = 500


def find_replacements(
    conn: sqlite3.Connection,
    volume_ids: list[int],
    find: str,
    replace: str,
    *,
    ignore_case: bool = False,
    whole_word: bool = False,
) -> list[Replacement]:
    """Translations containing ``find`` (literal text, not a pattern) and what they would become.

    Locked and unlocked text alike: replacing is your own explicit act, applied as a hand edit.
    """
    if not find:
        return []
    body = re.escape(to_searchable(find))
    pattern = re.compile(
        rf"(?<!\w){body}(?!\w)" if whole_word else body, re.I if ignore_case else 0
    )
    out: list[Replacement] = []
    for vol in volume_ids:
        segs = repo.list_segments(conn, volume_id=vol)
        trs = repo.get_translations(conn, [s.id for s in segs])
        for s in segs:
            tr = trs.get(s.id)
            if tr is None or not pattern.search(shown := to_searchable(tr.text)):
                continue
            after = from_searchable(pattern.sub(lambda _m: replace, shown))
            out.append(
                Replacement(
                    segment_id=s.id,
                    volume_id=vol,
                    ordinal=s.ordinal,
                    before=tr.text,
                    after=after,
                    error=preview_apply(s.source_text, after),
                )
            )
            if len(out) >= MAX_REPLACEMENTS:
                return out
    return out


def apply_replacements(
    conn: sqlite3.Connection, picked: list[Replacement], *, lock: bool = False
) -> tuple[int, int]:
    """Write previewed replacements; returns (applied, skipped).

    A line stays what it was (machine text stays unlocked; a hand edit stays locked) unless
    ``lock``, which writes every line as a locked hand edit (release audit 2026-12-15).

    A row is skipped when it is invalid or the text changed since the preview, so a replace
    never overwrites something newer than what you looked at.
    """
    applied = skipped = 0
    # One write transaction: a hand edit landing between the check and the write would
    # otherwise be overwritten by a replacement computed from the older text.
    with transaction(conn):
        for r in picked:
            current = repo.get_translations(conn, [r.segment_id]).get(r.segment_id)
            if (
                r.error is not None
                or r.after == r.before  # nothing changes: do not lock the line for nothing
                or current is None
                or current.text != r.before
            ):
                skipped += 1
                continue
            if lock or current.human_locked:
                repo.set_human_translation(conn, segment_id=r.segment_id, text=r.after)
            else:
                repo.replace_unlocked_text(conn, segment_id=r.segment_id, text=r.after)
            applied += 1
    return applied, skipped


class HandEditError(ValueError):
    """A hand edit that could not be printed: empty, or its placeholder tags are broken."""


def check_hand_edit(source_text: str, translated: str) -> None:
    """Refuse a hand edit the export could not apply, naming the tags to put right."""
    from yomiflow.content.segment.placeholder import validate

    if not translated.strip():
        raise coded(HandEditError("bản dịch trống"), "translation_empty")
    try:
        validate(skeleton_from_text(source_text), translated)
    except PlaceholderError as exc:
        tags = ", ".join(exc.tags)
        if exc.only_missing:
            raise coded(
                HandEditError(f"thiếu thẻ {tags}: chép lại từ câu gốc vào đúng chỗ"),
                "tags_missing",
                tags=tags,
            ) from exc
        raise coded(
            HandEditError(
                f"thẻ {tags} chưa đúng: mỗi thẻ của câu gốc phải có đúng một lần, viết và lồng"
                " nhau như câu gốc"
            ),
            "tags_wrong",
            tags=tags,
        ) from exc


def preview_apply(source_text: str, translated: str) -> str | None:
    """What :func:`check_hand_edit` would refuse, or None when the edit is valid."""
    try:
        check_hand_edit(source_text, translated)
    except HandEditError as exc:
        return str(exc)
    return None
