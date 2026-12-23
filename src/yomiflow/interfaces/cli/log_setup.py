"""Logging of a CLI run: the console format and the private log file."""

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


def _add_file_log(settings: Settings) -> None:
    """Keep a log of long runs in the data dir (the terminal scrolls away), keys redacted."""
    path = (settings.data_dir / "logs" / "yomiflow.log").resolve()
    root = logging.getLogger()
    if any(getattr(h, "baseFilename", None) == str(path) for h in root.handlers):
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    console_level = root.level or logging.WARNING
    for existing in root.handlers:  # raising the root level below must not flood the console
        if existing.level == logging.NOTSET:
            existing.setLevel(console_level)
    handler = _PrivateLog(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.setLevel(logging.INFO)
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)  # the file wants INFO; the console handler keeps its level
    install_log_redaction()  # the filter is per handler: cover the one just added


# Level names a person reads on the console; the log file keeps logging's own (_add_file_log).
_LEVELS_VI = {
    logging.DEBUG: "gỡ lỗi",
    logging.INFO: "thông tin",
    logging.WARNING: "cảnh báo",
    logging.ERROR: "lỗi",
    logging.CRITICAL: "lỗi nghiêm trọng",
}


class _ConsoleFormatter(logging.Formatter):
    """``cảnh báo: <message>`` on the console: a person needs the message, not the module that
    logged it; ``-v`` adds the logger name for whoever debugs."""

    def __init__(self, *, verbose: bool) -> None:
        super().__init__()
        self.verbose = verbose

    def formatMessage(self, record: logging.LogRecord) -> str:
        label = _LEVELS_VI.get(record.levelno, record.levelname.lower())
        where = f" {record.name}" if self.verbose else ""
        return f"{label}{where}: {record.message}"


def _console_logging(*, verbose: bool) -> None:
    """Console logging for a command; called again per ``main`` (tests run many in one process).

    Only plain stream handlers get the console format: file handlers keep timestamps, and a
    test harness's own handlers keep theirs.
    """
    logging.basicConfig(level=logging.INFO if verbose else logging.WARNING)
    for handler in logging.getLogger().handlers:
        if type(handler) is logging.StreamHandler:
            handler.setFormatter(_ConsoleFormatter(verbose=verbose))
