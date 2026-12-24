"""Logging of a CLI run: the console format."""

from __future__ import annotations

import logging

# Level names a person reads on the console; the log file keeps logging's own (usecases/file_log).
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
