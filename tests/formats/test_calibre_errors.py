"""Calibre subprocess error handling and format content-sniffing edge cases."""

from __future__ import annotations

import logging
import subprocess
import zipfile
from pathlib import Path

import pytest

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats import MAX_TXT_BYTES, calibre, ensure_epub, probe
from yomiflow.content.formats.errors import DrmError, FormatError, UnsupportedFormatError
from yomiflow.shared.errors import code_of


def _code(err: BaseException) -> str | None:
    found = code_of(err)
    return found[0] if found else None


def test_find_ebook_convert_precedence_and_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "ebook-convert"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setenv("YOMIFLOW_EBOOK_CONVERT", str(exe))
    assert calibre.find_ebook_convert() == str(exe)

    # Non-existent env path falls through to shutil.which, then _CANDIDATES.
    monkeypatch.setenv("YOMIFLOW_EBOOK_CONVERT", str(tmp_path / "missing"))
    monkeypatch.setattr(
        "yomiflow.content.formats.calibre.shutil.which", lambda _n: "/opt/ebook-convert"
    )
    assert calibre.find_ebook_convert() == "/opt/ebook-convert"

    cand = tmp_path / "cand-ebook-convert"
    cand.write_text("", encoding="utf-8")
    monkeypatch.setattr("yomiflow.content.formats.calibre.shutil.which", lambda _n: None)
    monkeypatch.setattr(calibre, "_CANDIDATES", (str(tmp_path / "nope"), str(cand)))
    assert calibre.find_ebook_convert() == str(cand)

    monkeypatch.setattr(calibre, "_CANDIDATES", (str(tmp_path / "nope"),))
    assert calibre.find_ebook_convert() is None


def test_calibre_convert_error_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    src = tmp_path / "book.mobi"
    src.write_bytes(b"data")
    dst = tmp_path / "out" / "book.epub"

    # Missing binary
    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: None)
    with pytest.raises(UnsupportedFormatError) as missing:
        calibre.convert(src, dst)
    assert _code(missing.value) == "calibre_missing"

    # Windows .bat/.cmd refused
    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: r"C:\Calibre\ebook-convert.CMD")
    monkeypatch.setattr("yomiflow.content.formats.calibre.sys.platform", "win32")
    with pytest.raises(FormatError) as bat:
        calibre.convert(src, dst)
    assert _code(bat.value) == "calibre_not_executable"
    monkeypatch.setattr("yomiflow.content.formats.calibre.sys.platform", "linux")

    monkeypatch.setattr(calibre, "find_ebook_convert", lambda: "/usr/bin/ebook-convert")

    # Timeout
    def timeout_run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(["ebook-convert"], 12)

    monkeypatch.setattr(subprocess, "run", timeout_run)
    with pytest.raises(FormatError) as timed:
        calibre.convert(src, dst, timeout=12)
    assert code_of(timed.value) == ("calibre_timeout", {"seconds": 12})

    # OSError spawning
    def oserr_run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "run", oserr_run)
    with pytest.raises(FormatError) as cannot:
        calibre.convert(src, dst)
    assert _code(cannot.value) == "calibre_cannot_run"

    # DRM reported on stdout (when stderr is empty)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 1, "Digital Rights Management", ""),
    )
    with pytest.raises(DrmError) as drm:
        calibre.convert(src, dst)
    assert _code(drm.value) == "drm"

    # Generic non-zero exit code
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 3, "", "corrupt mobi header"),
    )
    with (
        caplog.at_level(logging.WARNING, logger="yomiflow.content.formats.calibre"),
        pytest.raises(FormatError) as failed,
    ):
        calibre.convert(src, dst)
    assert code_of(failed.value) == ("calibre_failed", {"exit": 3})
    assert any("mã 3" in r.message for r in caplog.records)

    # Return code 0 but no output file (or empty output file)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_a, **_k: subprocess.CompletedProcess([], 0, "", ""),
    )
    with pytest.raises(FormatError) as no_out:
        calibre.convert(src, dst)
    assert _code(no_out.value) == "calibre_no_output"

    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(b"")
    with pytest.raises(FormatError) as empty_out:
        calibre.convert(src, dst)
    assert _code(empty_out.value) == "calibre_no_output"

    # Oversized output is deleted and refused
    monkeypatch.setattr(calibre, "MAX_OUTPUT", 10)
    dst.write_bytes(b"0123456789abcdef")
    with pytest.raises(FormatError) as too_big:
        calibre.convert(src, dst)
    assert _code(too_big.value) == "calibre_output_too_large"
    assert not dst.exists()


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    import io

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_probe_handles_zip_variants_legacy_formats_and_errors(tmp_path: Path) -> None:
    # EPUB without mimetype entry (container.xml fallback)
    assert probe(_zip_bytes({"META-INF/container.xml": b"<container/>"})) == "epub"
    # DOCX and ODT -> calibre
    assert probe(_zip_bytes({"word/document.xml": b"<w:document/>"})) == "calibre"
    assert probe(_zip_bytes({"content.xml": b"<office:document-content/>"})) == "calibre"
    # Unknown zip -> file_zip_unknown
    with pytest.raises(UnsupportedFormatError) as unk_zip:
        probe(_zip_bytes({"hello.txt": b"hi"}))
    assert _code(unk_zip.value) == "file_zip_unknown"
    # Broken zip header -> file_zip_broken
    with pytest.raises(FormatError) as bad_zip:
        probe(b"PK\x03\x04not-a-valid-zip-central-directory")
    assert _code(bad_zip.value) == "file_zip_broken"

    # Legacy Mobipocket / PalmDOC / FB2 / RTF
    assert probe(b"\x00" * 60 + b"TEXtREAd" + b"\x00" * 32) == "calibre"
    assert probe(b"{\\rtf1\\ansi Hello}") == "calibre"
    assert probe(b'<?xml version="1.0"?><FictionBook/>') == "calibre"

    # KFX (both headers) and PDF refused with specific codes
    for magic in (b"\xeaDRMIONrest", b"CONT\x02rest"):
        with pytest.raises(UnsupportedFormatError) as kfx:
            probe(magic)
        assert _code(kfx.value) == "format_kfx"

    # Binary garbage with NUL (not UTF-16 BOM) -> format_unknown
    with pytest.raises(UnsupportedFormatError) as unk:
        probe(b"\x89PNG\r\n\x1a\n\x00\x00", "image.bin")
    assert _code(unk.value) == "format_unknown"
    # UTF-16 BOM contains NULs and is valid TXT
    assert probe("Hello".encode("utf-16"), "book.txt") == "txt"

    # Mislabelled .epub and other binary suffixes
    with pytest.raises(EpubError) as not_zip:
        probe(b"plain text", "fake.epub")
    assert _code(not_zip.value) == "epub_not_zip"
    with pytest.raises(FormatError) as bad_mobi:
        probe(b"plain text", "fake.mobi")
    assert code_of(bad_mobi.value) == ("format_invalid", {"name": "fake.mobi", "format": "MOBI"})


def test_ensure_epub_refuses_missing_file_and_oversized_txt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(FormatError) as missing:
        ensure_epub(tmp_path / "does-not-exist.epub", tmp_path / "work")
    assert _code(missing.value) == "file_missing"

    big = tmp_path / "huge.txt"
    big.write_text("Chapter 1\n\n" + "a" * 64, encoding="utf-8")
    monkeypatch.setattr("yomiflow.content.formats.MAX_TXT_BYTES", 32)
    assert MAX_TXT_BYTES > 0
    with pytest.raises(FormatError) as too_big:
        ensure_epub(big, tmp_path / "work")
    assert code_of(too_big.value) == ("text_too_large", {"mb": 256})
