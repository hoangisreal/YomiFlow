"""Where the config and data folders are on each OS (ADR-0013). No settings are read here."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import platformdirs

logger = logging.getLogger(__name__)

_legacy_hinted = False


def config_dir() -> Path:
    """``$XDG_CONFIG_HOME/yomiflow`` → Linux ``~/.config/yomiflow`` → on Windows/macOS an existing
    ``~/.config/yomiflow`` (it holds the secret store: kept, never moved) → the OS config folder
    (%LOCALAPPDATA%\\YomiFlow, ~/Library/Application Support/YomiFlow)."""
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return Path(xdg) / "yomiflow"
    legacy = Path.home() / ".config" / "yomiflow"
    if sys.platform not in ("win32", "darwin"):
        return legacy
    os_dir = Path(platformdirs.user_config_dir("YomiFlow", appauthor=False))
    if legacy.is_dir():
        global _legacy_hinted
        if not _legacy_hinted:  # called for every path under it: say it once
            _legacy_hinted = True
            logger.info("using %s; move it to %s to use the OS config folder", legacy, os_dir)
        return legacy
    return os_dir


LEGACY_DATA_DIR = Path("data")


def default_data_dir() -> Path:
    """``$YOMIFLOW_DATA_DIR`` → legacy ``./data`` holding our DB → the OS user data dir.

    The desktop app has no meaningful working directory, so the default is the per-OS
    location (~/.local/share/YomiFlow, %LOCALAPPDATA%\\YomiFlow, ~/Library/Application
    Support/YomiFlow). An existing ``./data`` library keeps working; we only suggest moving it.
    """
    override = os.environ.get("YOMIFLOW_DATA_DIR")
    if override:
        return Path(override)
    user_dir = Path(platformdirs.user_data_dir("YomiFlow", appauthor=False))
    if (LEGACY_DATA_DIR / "yomiflow.db").is_file():
        logger.info(
            "using legacy ./data; move it to %s (or set YOMIFLOW_DATA_DIR) to use it "
            "from any folder and from the desktop app",
            user_dir,
        )
        return LEGACY_DATA_DIR
    return user_dir
