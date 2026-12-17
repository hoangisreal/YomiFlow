"""Other e-book formats → EPUB through Calibre's ``ebook-convert`` (ADR-0002).

Calibre is GPL-3 and is never bundled or imported: it runs as a separate process the user
installed, with an argument list (no shell), a time limit and an output size check.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from yomiflow.errors import coded
from yomiflow.formats.errors import DrmError, FormatError, UnsupportedFormatError
from yomiflow.llm.keys import scrubbed_env

logger = logging.getLogger(__name__)

TIMEOUT_S = 600
MAX_OUTPUT = 1 << 30
_CANDIDATES = (
    "/Applications/calibre.app/Contents/MacOS/ebook-convert",
    r"C:\Program Files\Calibre2\ebook-convert.exe",
    r"C:\Program Files (x86)\Calibre2\ebook-convert.exe",
)
_DRM_MARKERS = ("drm", "digital rights management")


def find_ebook_convert() -> str | None:
    """``YOMIFLOW_EBOOK_CONVERT`` → PATH → the installer's usual places."""
    env = os.environ.get("YOMIFLOW_EBOOK_CONVERT")
    if env and Path(env).is_file():
        return env
    found = shutil.which("ebook-convert")
    if found:
        return found
    return next((c for c in _CANDIDATES if Path(c).is_file()), None)


def convert(src: Path, dst: Path, *, timeout: float = TIMEOUT_S) -> Path:
    """Convert ``src`` to EPUB at ``dst``; typed errors for missing Calibre, DRM and failures."""
    exe = find_ebook_convert()
    if exe is None:
        raise coded(
            UnsupportedFormatError(
                f"định dạng {src.suffix or '(không đuôi)'} cần Calibre (ebook-convert) để "
                "chuyển sang EPUB; cài Calibre từ calibre-ebook.com rồi thử lại"
            ),
            "calibre_missing",
            ext=src.suffix,
        )
    dst.parent.mkdir(parents=True, exist_ok=True)
    argv = [exe, str(src), str(dst)]
    if sys.platform == "win32" and exe.lower().endswith((".bat", ".cmd")):
        raise coded(
            FormatError("ebook-convert phải là tệp thực thi, không phải script .bat/.cmd"),
            "calibre_not_executable",
        )
    try:
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            # Diagnostics only (never book text): the Windows locale codec would crash on
            # Calibre's UTF-8 output.
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=scrubbed_env(),  # a converter needs no API keys
        )
    except subprocess.TimeoutExpired as exc:
        raise coded(
            FormatError(f"Calibre chuyển đổi quá {int(timeout)} giây, đã dừng"),
            "calibre_timeout",
            seconds=int(timeout),
        ) from exc
    except OSError as exc:
        raise coded(
            FormatError(f"không chạy được ebook-convert: {exc}"),
            "calibre_cannot_run",
            reason=str(exc),
        ) from exc
    tail = (proc.stderr or proc.stdout or "")[-2000:]
    if proc.returncode != 0:
        if any(m in tail.lower() for m in _DRM_MARKERS):
            raise coded(
                DrmError("sách có DRM: YomiFlow không gỡ DRM. Chỉ dùng sách không khóa bạn sở hữu"),
                "drm",
            )
        logger.warning("ebook-convert failed (%d): %s", proc.returncode, tail)
        raise coded(
            FormatError(f"Calibre không chuyển được tệp (mã {proc.returncode})"),
            "calibre_failed",
            exit=proc.returncode,
        )
    if not dst.is_file() or dst.stat().st_size == 0:
        raise coded(FormatError("Calibre không tạo ra tệp EPUB"), "calibre_no_output")
    if dst.stat().st_size > MAX_OUTPUT:
        dst.unlink()
        raise coded(FormatError("tệp EPUB do Calibre tạo quá lớn"), "calibre_output_too_large")
    return dst
