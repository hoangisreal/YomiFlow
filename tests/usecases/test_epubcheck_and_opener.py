"""External epubcheck wrapper (library.epubcheck) and cross-platform opener branches."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from yomiflow.infra.system import opener
from yomiflow.shared.errors import code_of
from yomiflow.usecases.library.epubcheck import epubcheck_report


@pytest.mark.epubcheck
def test_epubcheck_handles_missing_ok_warnings_scrubbed_env_and_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    book = tmp_path / "out.epub"
    book.write_bytes(b"PK")

    # Not installed -> None
    monkeypatch.setattr("yomiflow.usecases.library.epubcheck.shutil.which", lambda _n: None)
    assert epubcheck_report(book) is None

    monkeypatch.setattr(
        "yomiflow.usecases.library.epubcheck.shutil.which", lambda _n: "/usr/bin/epubcheck"
    )
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-never-leak-to-epubcheck")
    seen_env: dict[str, str] = {}

    def ok_run(argv: list[str], **kw: Any) -> subprocess.CompletedProcess[str]:
        assert argv == ["/usr/bin/epubcheck", "--quiet", str(book)]
        seen_env.update(kw["env"])
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", ok_run)
    assert epubcheck_report(book) == "OK"
    assert "DEEPSEEK_API_KEY" not in seen_env

    # Long stderr/stdout output is truncated to the last 4000 chars.
    big = "X" * 5000 + "TAIL"
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda argv, **_k: subprocess.CompletedProcess(argv, 1, "", big),
    )
    res = epubcheck_report(book)
    assert res is not None and len(res) == 4000 and res.endswith("TAIL")

    # A failed check never reads as a clean book, not even when it says nothing or says "OK".
    for code, said in ((1, ""), (1, " \n"), (1, "OK\n"), (1, "ok"), (-9, "")):
        done = subprocess.CompletedProcess(["epubcheck"], code, said, "")
        monkeypatch.setattr(subprocess, "run", lambda *_a, done=done, **_k: done)
        silent = epubcheck_report(book)
        assert silent is not None and "failed" in silent and str(code) in silent, (code, said)

    # Warnings alone leave the exit code at 0; their text stays.
    warned = subprocess.CompletedProcess(["epubcheck"], 0, "WARNING(HTM-010)\n", "")
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: warned)
    assert epubcheck_report(book) == "WARNING(HTM-010)"

    # OSError & TimeoutExpired return readable text without raising.
    def fail_os(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise OSError("missing java")

    monkeypatch.setattr(subprocess, "run", fail_os)
    err = epubcheck_report(book)
    assert err is not None and "epubcheck did not run" in err and "missing java" in err

    def fail_timeout(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(["epubcheck"], 300)

    monkeypatch.setattr(subprocess, "run", fail_timeout)
    t_err = epubcheck_report(book)
    assert t_err is not None and "epubcheck did not run" in t_err

    # Custom provider API key env vars passed via extra_env_names are scrubbed.
    monkeypatch.setenv("MY_CUSTOM_VENDOR_SECRET_NAME", "custom-val-123")
    monkeypatch.setattr(subprocess, "run", ok_run)
    assert epubcheck_report(book, extra_env_names={"MY_CUSTOM_VENDOR_SECRET_NAME"}) == "OK"
    assert "MY_CUSTOM_VENDOR_SECRET_NAME" not in seen_env

    # On Windows, unsafe metacharacters in a .bat/.cmd epubcheck path are refused before run().
    monkeypatch.setattr("yomiflow.usecases.library.epubcheck.sys.platform", "win32")
    monkeypatch.setattr(
        "yomiflow.usecases.library.epubcheck.shutil.which", lambda _n: r"C:\tools\epubcheck.bat"
    )
    unsafe_book = tmp_path / "a&b.epub"
    unsafe_book.write_bytes(b"PK")
    called = False

    def fail_if_called(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        nonlocal called
        called = True
        raise AssertionError("should not execute unsafe .bat command")

    monkeypatch.setattr(subprocess, "run", fail_if_called)
    skipped = epubcheck_report(unsafe_book)
    assert not called and skipped is not None and skipped.startswith("epubcheck skipped:")


def test_opener_platform_branches_and_url_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # child_env restores LD_LIBRARY_PATH_ORIG or strips LD_LIBRARY_PATH when frozen.
    restored = opener.child_env(
        {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/sys/lib"}, frozen=True
    )
    assert restored["LD_LIBRARY_PATH"] == "/sys/lib" and "LD_LIBRARY_PATH_ORIG" not in restored
    stripped = opener.child_env({"LD_LIBRARY_PATH": "/bundle"}, frozen=True)
    assert "LD_LIBRARY_PATH" not in stripped
    kept = opener.child_env({"LD_LIBRARY_PATH": "/user"}, frozen=False)
    assert kept["LD_LIBRARY_PATH"] == "/user"

    # URL validation edge cases
    for bad in (
        "http://example.com",
        "file:///etc/passwd",
        "https://",
        "https://example.com/a b",
        "https://example.com/\x01",
        "https://example.com/" + "a" * opener.MAX_URL,
    ):
        with pytest.raises(ValueError) as exc:
            opener.open_link(bad)
        assert code_of(exc.value) == ("link_refused", {})

    # macOS uses `open`; TimeoutExpired on wait means the opener stayed running (OK).
    seen_argv: list[list[str]] = []

    class _SlowOpener:
        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired(["open"], timeout or 1)

    def fake_popen(argv: list[str], **_k: Any) -> _SlowOpener:
        seen_argv.append(argv)
        return _SlowOpener()

    monkeypatch.setattr("yomiflow.infra.system.opener.sys.platform", "darwin")
    monkeypatch.setattr("yomiflow.infra.system.opener.subprocess.Popen", fake_popen)
    opener.open_link("https://example.com/docs")
    assert seen_argv == [["open", "https://example.com/docs"]]

    # Non-zero exit raises OSError.
    class _FailOpener:
        def wait(self, timeout: float | None = None) -> int:
            return 3

    monkeypatch.setattr(
        "yomiflow.infra.system.opener.subprocess.Popen", lambda *_a, **_k: _FailOpener()
    )
    with pytest.raises(OSError, match="thoát với mã 3"):
        opener.open_folder(tmp_path)

    # Windows uses os.startfile.
    started: list[str] = []
    monkeypatch.setattr("yomiflow.infra.system.opener.sys.platform", "win32")
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    opener.open_folder(tmp_path)
    assert started == [str(tmp_path)]
