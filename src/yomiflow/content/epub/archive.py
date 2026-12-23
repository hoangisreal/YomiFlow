"""The zip under an EPUB: size limits, damaged entries, encryption names."""

from __future__ import annotations

import posixpath
import zipfile
import zlib
from pathlib import Path
from urllib.parse import unquote

from yomiflow.content.epub.errors import EpubError
from yomiflow.shared.errors import coded

# Untrusted zips are checked from their central directory before anything is read, and each
# entry is then read in small chunks that stop at its declared size: zf.read() would inflate up
# to 2 GiB before truncating to a (possibly lying) declared size.
MAX_ENTRIES = 10_000
MAX_UNCOMPRESSED = 1 << 30  # 1 GiB; light novels with art are well under 200 MB
MAX_RATIO = 100  # text compresses ~5-10x; zip bombs reach 1000x
_RATIO_MIN_SIZE = 1 << 20
# What a hostile or damaged zip may raise besides BadZipFile: encrypted entries (RuntimeError),
# unknown compression (NotImplementedError), corrupt streams (zlib.error, EOFError), bad headers.
ZIP_ERRORS = (
    zipfile.BadZipFile,
    RuntimeError,
    NotImplementedError,
    zlib.error,
    EOFError,
    ValueError,
)


_OCF_METHODS = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
_CHUNK = 1 << 16


def read_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Read one entry in bounded chunks.

    A positive read size makes zipfile inflate at most one chunk at a time and stop at the
    declared size; an entry that really holds more then fails its CRC instead of filling RAM.
    """
    out = bytearray()
    with zf.open(info) as fh:
        while chunk := fh.read(_CHUNK):
            out += chunk
    return bytes(out)


def container_path(uri: str) -> str:
    """CipherReference URIs are relative to the container root; tolerate a leading slash."""
    return posixpath.normpath(unquote(uri).lstrip("/"))


def check_zip(source: Path, infos: list[zipfile.ZipInfo]) -> None:
    odd = [i.filename for i in infos if i.compress_type not in _OCF_METHODS]
    if odd:  # OCF allows only stored and deflate; others also bypass bounded reads
        raise _too_big(f"{source}: kiểu nén zip không được hỗ trợ ở {odd[0]}", source)
    if len(infos) > MAX_ENTRIES:
        raise _too_big(f"{source}: {len(infos)} mục trong zip (giới hạn {MAX_ENTRIES})", source)
    total = sum(i.file_size for i in infos)
    if total > MAX_UNCOMPRESSED:
        raise _too_big(f"{source}: {total} byte khi giải nén (giới hạn {MAX_UNCOMPRESSED})", source)
    for i in infos:
        if i.file_size > _RATIO_MIN_SIZE and i.file_size > MAX_RATIO * max(i.compress_size, 1):
            raise _too_big(
                f"{source}: {i.filename} có tỉ lệ nén trên {MAX_RATIO}:1 (zip bomb?)", source
            )


def _too_big(message: str, source: Path) -> EpubError:
    """A zip this reader refuses to unpack (method, entry count, size, ratio)."""
    return coded(EpubError(message), "epub_unsafe_zip", name=source.name)
