"""Open a web link or a folder with the user's own browser / file manager.

The desktop shell ships no opener plugin, so "Get a key" used to copy the link and an export
had no "Open folder". The sidecar runs on the same machine as the window: it launches the
system opener (``xdg-open``, ``open``, ``os.startfile``). Only https links and folders this
app chose are opened; the page never names a path.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

from yomiflow.shared.errors import coded

MAX_URL = 2048
LAUNCH_WAIT_S = 1.0


def child_env(
    env: Mapping[str, str] | None = None, *, frozen: bool | None = None
) -> dict[str, str]:
    """The environment for the opener: a frozen (PyInstaller) sidecar points LD_LIBRARY_PATH at
    its own bundle, and a system ``xdg-open`` or browser must load the system libraries."""
    out = dict(os.environ if env is None else env)
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    orig = out.pop("LD_LIBRARY_PATH_ORIG", None)
    if orig is not None:
        out["LD_LIBRARY_PATH"] = orig
    elif frozen:
        out.pop("LD_LIBRARY_PATH", None)
    return out


def _launch(target: str) -> None:
    if sys.platform == "win32":
        os.startfile(target)  # type: ignore[attr-defined,unused-ignore]
        return
    argv = ["open", target] if sys.platform == "darwin" else ["xdg-open", target]
    proc = subprocess.Popen(
        argv,
        env=child_env(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    # The opener hands off and exits at once; a quick non-zero exit means nothing opened (no
    # default browser), so the page can copy the link instead. One still running is fine.
    try:
        code = proc.wait(timeout=LAUNCH_WAIT_S)
    except subprocess.TimeoutExpired:
        return
    if code != 0:
        raise OSError(f"{argv[0]} thoát với mã {code}")


def open_link(url: str) -> None:
    """Open an https link (a provider's key page, its docs, a sign-in page) in the browser."""
    parts = urlsplit(url)
    if (
        len(url) > MAX_URL
        or parts.scheme != "https"
        or not parts.hostname
        or any(c.isspace() or ord(c) < 32 for c in url)
    ):
        raise coded(ValueError("chỉ mở được link https"), "link_refused")
    _launch(url)


def open_folder(folder: Path) -> None:
    """Show a folder the app wrote to (Downloads) in the file manager."""
    _launch(str(folder))
