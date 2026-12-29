"""Input formats: everything becomes an EPUB before the normal pipeline (ADR-0002).

The kind is told from the bytes, not the file name, so a ``.txt`` that is really an EPUB (or an
EPUB renamed ``.zip``) still takes the right path.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from yomiflow.content.epub.archive import ZIP_ERRORS
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats import calibre, txt
from yomiflow.content.formats.errors import (
    DrmError,
    EncodingError,
    FormatError,
    UnsupportedFormatError,
)
from yomiflow.shared.errors import coded

__all__ = [
    "Converted",
    "DrmError",
    "EncodingError",
    "FormatError",
    "Kind",
    "UnsupportedFormatError",
    "ensure_epub",
    "probe",
]

Kind = Literal["epub", "txt", "calibre"]
_PROBE_BYTES = 1 << 16
_BINARY_SUFFIXES = frozenset(
    {".epub", ".zip", ".mobi", ".azw", ".azw3", ".kfx", ".docx", ".odt", ".pdf", ".pdb", ".fb2z"}
)
MAX_TXT_BYTES = 256 << 20  # far above any novel; refuses a mislabelled disk image


def _detect(head: bytes, name: str, zip_path: Path | None) -> tuple[Kind, str]:
    """(kind, extension Calibre must see) from the content; raises for unreadable formats.

    Calibre picks its input plugin by extension, so a converted file is handed over under the
    extension of what it really is, not of its name (an upload is a temp ``.epub``).
    """
    if head.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(zip_path or io.BytesIO(head)) as zf:
                names = set(zf.namelist())
                # A real mimetype entry is 20 bytes; never inflate a hostile one (zip bomb).
                if (
                    "mimetype" in names
                    and zf.getinfo("mimetype").file_size < 64
                    and zf.read("mimetype").strip() == b"application/epub+zip"
                ):
                    return "epub", ".epub"
                if "META-INF/container.xml" in names:
                    return "epub", ".epub"
                if "word/document.xml" in names:
                    return "calibre", ".docx"
                if "content.xml" in names:
                    return "calibre", ".odt"
        except ZIP_ERRORS as exc:
            raise coded(FormatError("tệp zip hỏng hoặc bị mã hóa"), "file_zip_broken") from exc
        raise coded(UnsupportedFormatError("tệp zip không phải EPUB/DOCX/ODT"), "file_zip_unknown")
    if head[60:68] == b"BOOKMOBI":  # MOBI, AZW, AZW3 share the Mobipocket header
        return "calibre", ".azw3" if Path(name).suffix.lower() == ".azw3" else ".mobi"
    if head[60:68] == b"TEXtREAd":
        return "calibre", ".pdb"
    if head.startswith((b"\xeaDRMION", b"CONT\x02")):
        raise coded(
            UnsupportedFormatError("KFX (Kindle mới) không được hỗ trợ; tải bản EPUB/AZW3"),
            "format_kfx",
        )
    if head.startswith(b"%PDF"):
        raise coded(UnsupportedFormatError("PDF chưa được hỗ trợ (dự kiến sau v1)"), "format_pdf")
    if b"<FictionBook" in head[:2048]:
        return "calibre", ".fb2"
    if head.startswith(b"{\\rtf"):
        return "calibre", ".rtf"
    # UTF-16 and UTF-32, both ways round (UTF-32 LE starts as UTF-16 LE does).
    wide = head.startswith((b"\xff\xfe", b"\xfe\xff", b"\x00\x00\xfe\xff"))
    if b"\x00" in head and not wide:
        raise coded(
            UnsupportedFormatError(f"không nhận ra định dạng tệp {name or ''}".strip()),
            "format_unknown",
            name=name or "",
        )
    suffix = Path(name).suffix.lower()
    if suffix == ".epub":
        # Content first, but a ".epub" that is not a zip is a broken book, not a text file;
        # EpubError keeps the error name scripts already handle (docs/agents/SKILL.md).
        raise coded(
            EpubError(f"{name} không phải tệp EPUB hợp lệ (không phải zip)"),
            "epub_not_zip",
            name=name,
        )
    if suffix in _BINARY_SUFFIXES:
        raise coded(
            FormatError(f"{name} không phải tệp {suffix[1:].upper()} hợp lệ"),
            "format_invalid",
            name=name,
            format=suffix[1:].upper(),
        )
    return "txt", ".txt"


def probe(data: bytes, name: str = "", *, zip_path: Path | None = None) -> Kind:
    """What the file is, from its content; raises for formats YomiFlow will never read.

    ``data`` may be just the head of the file when ``zip_path`` lets a zip be opened from disk.
    """
    return _detect(data[:_PROBE_BYTES] if zip_path else data, name, zip_path)[0]


@dataclass(frozen=True, slots=True)
class Converted:
    path: Path  # the EPUB to import (the source itself for EPUB input)
    kind: Kind
    # sha256 of the file the user gave: a converted EPUB's bytes depend on the title and (for
    # Calibre) the clock, so duplicates are recognised by the source, not the EPUB.
    source_sha256: str
    encoding: str | None = None  # TXT only
    guessed_encoding: bool = False
    chapters: int | None = None  # TXT only: chapters found


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def ensure_epub(
    src: Path,
    work_dir: Path,
    *,
    encoding: str | None = None,
    title: str | None = None,
    name: str | None = None,
) -> Converted:
    """An EPUB for ``src``; converted files go to ``work_dir``.

    ``name`` is the name the user gave the file (an upload lands in a temp file); it decides
    whether a non-matching file is "broken" rather than plain text, and the default title.
    """
    name = name or src.name
    # A mistyped path is bad input (exit 7, one line), not a crash with a raw traceback.
    if not src.is_file():
        raise coded(FormatError(f"không tìm thấy tệp: {src}"), "file_missing", path=str(src))
    with src.open("rb") as fh:
        head = fh.read(_PROBE_BYTES)
    # Zips are probed from the file itself: reading a whole EPUB into memory just to look at
    # its mimetype is waste, and zipfile reads only the central directory.
    kind, ext = _detect(head, name, src)
    digest = _sha256(src)
    if kind == "epub":
        return Converted(src, kind, digest)
    work_dir.mkdir(parents=True, exist_ok=True)
    out = work_dir / "book.epub"
    if kind == "txt":
        if src.stat().st_size > MAX_TXT_BYTES:
            raise coded(
                FormatError("tệp văn bản quá lớn (giới hạn 256 MB)"), "text_too_large", mb=256
            )
        path, decoded, chapters = txt.txt_to_epub(
            src.read_bytes(), out, title=title or Path(name).stem or "Không tên", encoding=encoding
        )
        return Converted(
            path, kind, digest, decoded.encoding, decoded.guessed, chapters=len(chapters)
        )
    staged = work_dir / f"source{ext}"
    shutil.copyfile(src, staged)
    return Converted(calibre.convert(staged, out), kind, digest)
