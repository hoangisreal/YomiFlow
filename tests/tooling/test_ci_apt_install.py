"""CI installs Ubuntu packages without waiting out a slow mirror (ci_apt_install.sh)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
SCRIPT = REPO_ROOT / ".github" / "workflows" / "ci_apt_install.sh"
AZURE = "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
UBUNTU = "https://archive.ubuntu.com/ubuntu/\tpriority:2\n"
# Stand-ins on PATH: apt-get "times out" (124, as `timeout` does) while Azure is listed.
FAKES = {
    "sudo": 'exec "$@"',
    "timeout": 'shift 2; exec "$@"',
    "apt-get": """echo "$*" >> "$LOG"
case "$*" in *--download-only*) ! grep -q azure "$APT_MIRRORS" 2>/dev/null || exit 124 ;; esac""",
}


def _run(tmp_path: Path, mirrors: str | None) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    for name, body in FAKES.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    listed = tmp_path / "apt-mirrors.txt"
    if mirrors is not None:
        listed.write_text(mirrors, encoding="utf-8")
    log = tmp_path / "log"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "APT_MIRRORS": str(listed),
        "LOG": str(log),
    }
    done = subprocess.run(
        ["bash", str(SCRIPT), "--no-install-recommends", "calibre"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return done, log.read_text(encoding="utf-8").splitlines()


INSTALL = "install -y --no-install-recommends calibre"
DOWNLOAD = "install -y --download-only --no-install-recommends calibre"


@pytest.mark.skipif(sys.platform != "linux", reason="runs on Ubuntu runners only")
def test_a_slow_mirror_is_replaced_and_the_packages_installed(tmp_path: Path) -> None:
    done, calls = _run(tmp_path, AZURE + UBUNTU)
    assert done.returncode == 0, done.stderr
    assert calls == ["update", DOWNLOAD, "update", DOWNLOAD, INSTALL]
    assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == UBUNTU


@pytest.mark.skipif(sys.platform != "linux", reason="runs on Ubuntu runners only")
def test_a_good_mirror_is_asked_once_and_an_image_without_the_list_works(tmp_path: Path) -> None:
    done, calls = _run(tmp_path, None)
    assert (done.returncode, calls) == (0, ["update", DOWNLOAD, INSTALL])


@pytest.mark.skipif(sys.platform != "linux", reason="runs on Ubuntu runners only")
def test_the_only_mirror_is_never_removed_and_a_failure_is_one(tmp_path: Path) -> None:
    done, calls = _run(tmp_path, AZURE)
    assert done.returncode != 0
    assert INSTALL not in calls
    assert (tmp_path / "apt-mirrors.txt").read_text(encoding="utf-8") == AZURE


def test_workflows_install_ubuntu_packages_only_through_the_script() -> None:
    """Not the shots workflows: they run by hand and need the fonts Playwright adds."""
    for name in ("tests.yml", "desktop.yml"):
        text = (REPO_ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
        assert "apt-get" not in text and "--with-deps" not in text, name
