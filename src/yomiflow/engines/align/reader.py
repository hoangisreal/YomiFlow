"""Read the user's Vietnamese translation (EPUB or TXT) into chapters of plain paragraphs.

Only a file the user picked on their own disk is read: there is no download, no site-specific
parsing and no URL anywhere in this package (ADR-0017). The book is never stored whole; only
the paragraphs of chapters that pair with the English volume end up in the data folder.
"""

from __future__ import annotations

import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from yomiflow.content.epub.book import EpubBook
from yomiflow.content.epub.css import clean_book
from yomiflow.content.formats import EncodingError, FormatError, ensure_epub, probe
from yomiflow.content.segment.structure import segment_book
from yomiflow.shared.errors import code_of, coded

# A fan translation with illustrations is far below this; it stops a disk image picked by
# mistake before it is unzipped or decoded.
MAX_REFERENCE_BYTES = 256 << 20
# Share of words with Vietnamese letters (ă â đ ê ô ơ ư or a tone mark) below which the file is
# not Vietnamese: real Vietnamese prose sits well above half, English at ~0.
MIN_VI_WORD_SHARE = 0.2
_SAMPLE_CHARS = 200_000
_WORD = re.compile(r"[^\W\d_]+")


@dataclass(slots=True)
class RefChapter:
    title: str
    paragraphs: list[str] = field(default_factory=list)


def vietnamese_share(text: str) -> float:
    """Share of words carrying a Vietnamese letter (0..1)."""
    words = _WORD.findall(text[:_SAMPLE_CHARS])
    if not words:
        return 0.0
    return sum(1 for w in words if _vietnamese(w)) / len(words)


def _vietnamese(word: str) -> bool:
    # A tone mark or a modified vowel decomposes into a base letter + combining mark; đ does not.
    return "đ" in word.lower() or any(
        unicodedata.combining(c) for c in unicodedata.normalize("NFD", word)
    )


def read_reference(path: Path, *, name: str | None = None) -> list[RefChapter]:
    """Chapters (TOC/spine order) and their paragraphs, in plain NFC text.

    Raises a coded :class:`FormatError` for a file that is too large, not an EPUB or TXT, or
    not in Vietnamese; EPUB errors (broken zip, DRM) come from the shared reader.
    """
    name = name or path.name
    if not path.is_file():
        raise coded(FormatError(f"không tìm thấy tệp: {path}"), "file_missing", path=str(path))
    if path.stat().st_size > MAX_REFERENCE_BYTES:
        raise coded(
            FormatError(f"bản dịch quá lớn (giới hạn {MAX_REFERENCE_BYTES >> 20} MB)"),
            "reference_too_large",
            mb=MAX_REFERENCE_BYTES >> 20,
        )
    with path.open("rb") as fh:
        head = fh.read(1 << 16)
    if probe(head, name, zip_path=path) not in ("epub", "txt"):
        # MOBI/DOCX would need Calibre; one copy of the book in EPUB or TXT is enough here.
        raise coded(FormatError("bản dịch tham khảo phải là tệp EPUB hoặc TXT"), "reference_format")
    with tempfile.TemporaryDirectory(prefix="yf-ref-") as work:
        try:
            converted = ensure_epub(path, Path(work), name=name)
        except EncodingError as exc:
            if code_of(exc) != ("text_encoding_unknown", {}):
                raise
            # The import's advice ("pick an encoding") names an option this file has not got.
            raise coded(
                FormatError(
                    "không nhận ra bảng mã của tệp TXT; lưu lại tệp dạng UTF-8 rồi thử lại"
                ),
                "reference_encoding",
            ) from exc
        book = EpubBook.open(converted.path)
        clean_book(book)
        chapters = [
            RefChapter(
                title=unicodedata.normalize("NFC", ch.title),
                paragraphs=[
                    unicodedata.normalize("NFC", seg.skeleton.plain)
                    for seg in ch.segments
                    if seg.skeleton.plain.strip()
                ],
            )
            for ch in segment_book(book)
        ]
    chapters = [c for c in chapters if c.paragraphs]
    text = "\n".join(p for c in chapters for p in c.paragraphs)
    if not text.strip():
        raise coded(FormatError("bản dịch không có chữ nào đọc được"), "reference_empty")
    if vietnamese_share(text) < MIN_VI_WORD_SHARE:
        raise coded(
            FormatError("tệp này không giống bản dịch tiếng Việt (chọn nhầm bản tiếng Anh?)"),
            "reference_not_vietnamese",
        )
    return chapters
