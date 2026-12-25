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

from yomiflow.content.formats.errors import DrmError, FormatError, UnsupportedFormatError
from yomiflow.infra.llm.keys import scrubbed_env
from yomiflow.shared.errors import coded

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


_VENV_ENV_VARS = ("VIRTUAL_ENV", "PYTHONHOME", "PYTHONPATH")


def _calibre_env() -> dict[str, str]:
    """Scrubbed env without YomiFlow's virtualenv on PATH or PYTHON* variables.

    On Arch/Linux distros where ``/usr/bin/ebook-convert`` starts with ``#!/usr/bin/env python3``,
    an inherited ``.venv/bin`` makes Calibre import YomiFlow's venv (missing ``msgpack``, etc.).
    """
    env = scrubbed_env()
    for name in _VENV_ENV_VARS:
        env.pop(name, None)
    drop_dirs: set[str] = set()
    # Keep symlink paths unresolved: ``.venv/bin/python3`` often points to ``/usr/bin/python3``,
    # so resolving it would accidentally drop ``/usr/bin`` itself from PATH.
    if sys.prefix != sys.base_prefix:
        drop_dirs.add(os.path.normcase(os.path.abspath(Path(sys.prefix) / "bin")))
        drop_dirs.add(os.path.normcase(os.path.abspath(Path(sys.prefix) / "Scripts")))
        drop_dirs.add(os.path.normcase(os.path.abspath(Path(sys.executable).parent)))
    if venv := os.environ.get("VIRTUAL_ENV"):
        drop_dirs.add(os.path.normcase(os.path.abspath(Path(venv) / "bin")))
        drop_dirs.add(os.path.normcase(os.path.abspath(Path(venv) / "Scripts")))
    path_val = env.get("PATH")
    if path_val and drop_dirs:
        kept = [
            entry
            for entry in path_val.split(os.pathsep)
            if entry and os.path.normcase(os.path.abspath(entry)) not in drop_dirs
        ]
        env["PATH"] = os.pathsep.join(kept)
    return env


def require_calibre(suffix: str) -> str:
    """The path of ``ebook-convert``; a typed error when a file like this needs it."""
    exe = find_ebook_convert()
    if exe is None:
        raise coded(
            UnsupportedFormatError(
                f"định dạng {suffix or '(không đuôi)'} cần Calibre (ebook-convert) để "
                "chuyển sang EPUB; cài Calibre từ calibre-ebook.com rồi thử lại"
            ),
            "calibre_missing",
            ext=suffix,
        )
    return exe


def convert(src: Path, dst: Path, *, timeout: float = TIMEOUT_S) -> Path:
    """Convert ``src`` to EPUB at ``dst``; typed errors for missing Calibre, DRM and failures."""
    exe = require_calibre(src.suffix)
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
            env=_calibre_env(),  # no API keys and no inherited virtualenv for system Calibre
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
        logger.warning("ebook-convert lỗi (mã %d): %s", proc.returncode, tail)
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
