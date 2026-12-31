"""Write the Vietnamese EPUB: apply the stored translation to the original book.

``_source_segments`` repeats what ``importing.py`` did (cleanup, then segmentation), so every
block is found again by (document, index) and checked by source hash before it is patched.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sqlite3
import uuid
from collections.abc import Iterable, Iterator
from pathlib import Path

from lxml import etree
from pydantic import BaseModel, Field

from yomiflow.content.bible.io import load_bible
from yomiflow.content.epub.bilingual import SourceCopies
from yomiflow.content.epub.book import EpubBook, resolve_href
from yomiflow.content.epub.cover import MAX_COVER, cover_type
from yomiflow.content.epub.css import clean_book, make_horizontal
from yomiflow.content.epub.fonts import FontReport, fix_fonts
from yomiflow.content.epub.footnotes import FootnoteWriter
from yomiflow.content.epub.markup import XHTML, XML_BAD, XML_LANG
from yomiflow.content.epub.style import ExportStyle, StyleReport, apply_export_style
from yomiflow.content.epub.validate import check_epub
from yomiflow.content.segment.placeholder import (
    PlaceholderError,
    apply_translation,
)
from yomiflow.content.segment.structure import (
    LINE_CUTS_VERSION,
    LOOSE_BLOCKS_VERSION,
    PIPELINE_VERSION,
    Chapter,
    segment_book,
    vietnamese_marks,
)
from yomiflow.engines.lines import strip_note_codes, translator_note_of
from yomiflow.engines.translate.parse import polish
from yomiflow.infra.store import repo
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang
from yomiflow.usecases.library.epubcheck import NOT_RUN, epubcheck_report
from yomiflow.usecases.library.importing import source_file
from yomiflow.usecases.library.toc import TocTitles, translate_toc

logger = logging.getLogger(__name__)


class DamagedExportError(StoreError):
    """The new EPUB is not one a reading app opens; the file that was there stays."""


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
    source_faults: int = 0  # the first ones of them: the imported book has them too
    epubcheck: str | None = None
    epubcheck_ran: bool = True  # False: installed, but it could not be started or finished
    pipeline: int = PIPELINE_VERSION
    imported_pipeline: int = PIPELINE_VERSION
    pipeline_stale: bool = False  # imported by another pipeline: reimport before trusting export
    stale: int = 0  # applied segments still holding text from before a failed re-translation
    dry_run: int = 0  # written with a --dry-run's echo (English source): not counted as applied
    translator_notes: int = 0  # footnotes written (0 while the series has notes off, ADR-0019)
    bilingual: bool = False  # English original kept above each translated body paragraph
    bilingual_pairs: int = 0  # paragraphs shown in both languages
    style: StyleReport | None = None  # embedded font / typography applied on export (ADR-0022)

    @property
    def left_in_original(self) -> int:
        """Lines of the book without their translation, whatever the reason (a dry run has none)."""
        return self.untranslated + self.mismatched + len(self.failed)

    @property
    def new_warnings(self) -> int:
        """Those about this export; the reader can do nothing about the faults of the source."""
        return len(self.validation_warnings) - self.source_faults


_BCP47 = re.compile(r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})*$")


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


def _source_lang(book: EpubBook, lang: SourceLang) -> str:
    """The language tag of the original's copies: the book's own where it makes sense."""
    raw = next(iter(book.metadata("language")), "").strip().replace("_", "-")
    if not _BCP47.fullmatch(raw) or raw.lower().startswith("vi"):
        return lang  # a mislabelled book: the copies are still in the volume's language
    return raw


def _apply_lines(
    chapters: list[Chapter],
    rows: list[repo.SegmentRow],
    translations: dict[int, repo.TranslationRow],
    cut_now: set[int],
    report: ExportReport,
    *,
    copies: SourceCopies | None,
    notes: FootnoteWriter | None,
) -> TocTitles:
    """Put each stored translation in its place in the book and count what stays as it was."""
    titles = TocTitles()
    by_pos = {(r.doc_path, r.doc_index): r for r in rows}
    seen: set[tuple[str, int]] = set()
    for seg in (seg for ch in chapters for seg in ch.segments):
        seen.add((seg.doc_path, seg.index))
        met = titles.meet(seg)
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
        report.long_translated += row.id in cut_now
        # v0.1.3's AI review could store note codes in the text; they never reach a book.
        vi_text = strip_note_codes(tr.text, row.source_text)
        block = None
        if copies is not None and seg.kind == "text":
            block = copies.before(seg.doc_path, seg.element, seg.flat_text)
        # A line you wrote is printed as you wrote it (ADR-0007): polish repairs model slips and
        # would split a word whose first letters you set in italics ("<t1>Kh</t1>ông").
        yours = tr.human_locked or tr.origin in ("human", "override")
        text = repo.nfc(vi_text) if yours else polish(row.source_text, vi_text)
        try:
            apply_translation(seg.element, seg.skeleton, text)
        except PlaceholderError as exc:
            report.failed.append(f"segment {row.id}: {exc}")
            continue
        if copies is not None and block is not None:
            copies.after(block, seg.element)
        report.applied += 1
        report.stale += tr.flag in repo.OLD_TEXT_FLAGS
        if notes is not None and (note := translator_note_of(tr.notes)) is not None:
            notes.add(seg.doc_path, seg.element, note)
        titles.translated(met, vi_text)
    # Stored segments the current pipeline no longer produces would vanish from the book.
    report.mismatched += sum(1 for r in rows if (r.doc_path, r.doc_index) not in seen)
    return titles


def _name_book(book: EpubBook, vol: repo.VolumeRow, title: str | None, *, bilingual: bool) -> None:
    # Its own identity, so reading apps and Calibre do not merge it with the English book;
    # uuid5 keeps it stable across exports (reading positions survive a re-export).
    # The bilingual book is another book again: both can sit in one Calibre library.
    seed = book.unique_identifier() or vol.source_sha256
    kind = "yomiflow-vi-bilingual:" if bilingual else "yomiflow-vi:"
    book.set_identifier(f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, kind + seed)}")
    if title and title.strip():
        book.set_title(title.strip())
    else:
        if not book.metadata("title"):  # required, and what the reader's shelf shows
            book.set_title(vol.title)
        if bilingual and "(song ngữ)" not in book.title.lower():
            book.set_title(f"{book.title} (song ngữ)")
    if vol.ordinal > 0:
        book.set_series(vol.series_name, vol.ordinal)


def _refuse_damaged(staged: Path, source: Path, report: ExportReport) -> None:
    """Raise when the new file is broken where the imported book is not; list what is left."""
    structure, leaks = check_epub(staged)
    # A chapter that is broken in the imported book too is not this export's doing, and reading
    # apps have coped. Refusing it would keep the reader from the book they paid for.
    known = {fault.place for fault in check_epub(source).structure} if structure else set()
    if damage := [fault.text for fault in structure if fault.place not in known]:
        raise coded(
            DamagedExportError(
                f"sách EPUB vừa tạo bị hỏng nên không được lưu ({damage[0]}); tệp xuất trước "
                "đó, nếu có, vẫn còn nguyên"
            ),
            "export_damaged",
            reason=damage[0],
        )
    report.validation_warnings = [*(fault.text for fault in structure), *leaks]
    report.source_faults = len(structure)


def _settle_pipeline(
    conn: sqlite3.Connection, vol: repo.VolumeRow, report: ExportReport, *, older_rules: bool
) -> None:
    """Whether the volume still fits the current pipeline, said in the report and the log."""
    if older_rules and not report.mismatched:
        # Every segment found its place under the rules the volume was imported with: the export
        # is whole and the volume keeps its version, or the next one would look with the new cuts.
        report.pipeline_stale = False
        if report.long_untranslated:
            logger.warning(
                "%d đoạn quá dài chưa dịch được; nhập lại tập %d (reimport) để cắt ngắn chúng",
                report.long_untranslated,
                vol.id,
            )
    if report.mismatched:
        logger.warning("%d đoạn không còn khớp với EPUB gốc", report.mismatched)
    if report.pipeline_stale and not report.mismatched:
        # Every stored segment matched the current pipeline one to one: the stamp is proven.
        repo.set_volume_pipeline(conn, vol.id, PIPELINE_VERSION)
    elif report.pipeline_stale:
        logger.warning(
            "tập %d được nhập bằng pipeline %d, bản hiện tại là %d: hãy nhập lại",
            vol.id,
            vol.pipeline_version,
            PIPELINE_VERSION,
        )


def illustrations(book: EpubBook) -> Iterator[tuple[str, etree._Element, str, bytes]]:
    """Only manifest rasters actually displayed in a chapter. Never accept a client path."""
    for doc in book.spine_documents():
        for img in book.document(doc.path).iter(f"{XHTML}img"):
            path = resolve_href(doc.path, img.get("src", ""))
            kind = cover_type(path)
            item = book.item_by_path(path)
            if not kind or not item or item.media_type != kind or not book.has(path):
                continue
            data = book.read_bytes(path)
            if not data or len(data) > MAX_COVER:
                continue
            parent = img.getparent()
            anchor = parent if parent is not None and parent.tag == f"{XHTML}picture" else img
            yield hashlib.sha256(path.encode()).hexdigest()[:24], anchor, kind, data


def _caption(book: EpubBook, captions: dict[str, str]) -> None:
    remaining = set(captions)
    for key, img, _, _ in illustrations(book):
        if key not in captions:
            continue
        text = captions[key].strip()
        if not text or XML_BAD.search(text):
            continue
        remaining.discard(key)
        parent = img.getparent()
        tag = "p" if parent is not None and parent.tag == f"{XHTML}body" else "span"
        label = etree.Element(f"{XHTML}{tag}")
        label.set(XML_LANG, "vi")
        label.set("style", "display: block; text-align: center")
        label.text = text
        label.tail, img.tail = img.tail, None
        img.addnext(label)
    if remaining:
        raise coded(StoreError("Ảnh hoặc chú thích không hợp lệ."), "invalid_caption")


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
    captions: dict[str, str] | None = None,
    fonts_dir: Path | None = None,
    extra_env_names: Iterable[str] | None = None,
    elsewhere: bool = False,
) -> ExportReport:
    """Write the Vietnamese EPUB; ``bilingual`` keeps each English body paragraph above its
    translation (`epub/bilingual.py`). ``elsewhere``: ``out`` is not in the library's folder of
    exports."""
    # Before the first line is read: a change made while the book is being written is not in it.
    read = {
        repo.READ_AFTER: repo.last_event_id(conn),
        repo.NEWEST_LINE: repo.last_change(conn, volume_id),
        repo.ELSEWHERE: elsewhere,
    }
    vol = repo.get_volume(conn, volume_id)
    lang: SourceLang = "ja" if vol.source_lang == "ja" else "en"
    rows = repo.list_segments(conn, volume_id=volume_id)
    book, chapters, cut_rows = _source_segments(vol, rows, lang, books_dir)
    source_lang = _source_lang(book, lang)
    copies = SourceCopies(book) if bilingual else None
    translations = repo.get_translations(conn, [r.id for r in rows])
    # Notes off: no writer, so the book is byte for byte what it was before the option.
    notes = FootnoteWriter(book) if load_bible(conn, vol.series_id).translator_notes else None
    report = ExportReport(
        output=str(out.resolve()),  # the web server resolves it against its own cwd
        imported_pipeline=vol.pipeline_version,
        pipeline_stale=vol.pipeline_version != PIPELINE_VERSION,
        bilingual=bilingual,
    )
    titles = _apply_lines(
        chapters, rows, translations, cut_rows or set(), report, copies=copies, notes=notes
    )
    if notes is not None:
        report.translator_notes = notes.finish()
    translate_toc(book, titles)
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
    if copies is not None:
        # After set_language, which would relabel the copies' source lang as Vietnamese.
        report.bilingual_pairs = copies.write(source_lang=source_lang)
    if captions:
        _caption(book, captions)
    if style is not None and not style.is_neutral():
        report.style = apply_export_style(book, style, fonts_dir=fonts_dir)
    _name_book(book, vol, title, bilingual=bilingual)
    out.parent.mkdir(parents=True, exist_ok=True)

    source = source_file(vol.source_path, books_dir)
    book.save(out, check=lambda staged: _refuse_damaged(staged, source, report))
    # Again now: writing replaced a link there, or changed the case of the name (Windows).
    report.output = str(out.resolve())
    if report.validation_warnings:
        logger.warning(
            "EPUB xuất ra có cảnh báo kiểm tra: %s", "; ".join(report.validation_warnings)
        )
    _settle_pipeline(conn, vol, report, older_rules=cut_rows is not None)
    if run_epubcheck:
        report.epubcheck = epubcheck_report(out, extra_env_names=extra_env_names)
        report.epubcheck_ran = not (report.epubcheck or "").startswith(NOT_RUN)
    repo.add_event(conn, volume_id=volume_id, kind="export", payload=report.model_dump() | read)
    return report
