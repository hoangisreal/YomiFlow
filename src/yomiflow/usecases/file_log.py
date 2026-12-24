"""The private log file in the data dir, shared by the CLI and the desktop sidecar."""

from __future__ import annotations

import logging
import logging.handlers
import os

from yomiflow.infra.llm.keys import install_log_redaction
from yomiflow.usecases.config import Settings


class _PrivateLog(logging.handlers.RotatingFileHandler):
    """Log files hold book titles and model replies: readable by this user only (0600)."""

    def _open(self):  # type: ignore[no-untyped-def]  # the supertype's return type is private
        # Created 0600 first (also after each rotation), then opened as usual.
        os.close(os.open(self.baseFilename, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600))
        return super()._open()


def add_file_log(settings: Settings, name: str = "yomiflow.log") -> None:
    """Keep a log of long runs in the data dir (the terminal scrolls away), keys redacted."""
    path = (settings.data_dir / "logs" / name).resolve()
    root = logging.getLogger()
    if any(getattr(h, "baseFilename", None) == str(path) for h in root.handlers):
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    console_level = root.level or logging.WARNING
    for existing in root.handlers:  # raising the root level below must not flood the console
        if existing.level == logging.NOTSET:
            existing.setLevel(console_level)
    handler = _PrivateLog(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    # The line number is what a saved report can show of a message (services/monitor.py).
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s:%(lineno)d: %(message)s")
    )
    handler.setLevel(logging.INFO)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)  # the file wants INFO; the console handler keeps its level
    install_log_redaction()  # the filter is per handler: cover the one just added
