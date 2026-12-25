"""What the CLI writes: errors, warnings, progress and the ``--json`` lines; exit codes."""

from __future__ import annotations

import enum
import json
import re
import sys
import threading
from typing import Any, TextIO

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.llm.keys import redact
from yomiflow.infra.secrets.store import SecretStoreError


class ExitCode(enum.IntEnum):
    """Stable exit codes for scripts and agents (ADR-0012)."""

    OK = 0
    ERROR = 1  # anything else, including a run that left failed segments
    USAGE = 2  # bad arguments or config, or a paid command not confirmed
    NEEDS_REVIEW = 3  # the queue waits for a bible approval
    BUDGET = 4  # the volume budget would be exceeded
    QUOTA = 5  # plan quota used up or no credit left
    AUTH = 6  # missing/rejected key, signed out, secret store locked or broken
    BAD_INPUT = 7  # the input file is not a usable book
    INTERRUPTED = 130


def exit_code_for(exc: BaseException) -> ExitCode:
    from yomiflow.infra.llm.cli import QuotaExhaustedError
    from yomiflow.infra.llm.errors import AccountError, BudgetExceededError, MissingAPIKeyError

    if isinstance(exc, BudgetExceededError):
        return ExitCode.BUDGET
    if isinstance(exc, QuotaExhaustedError) or (
        isinstance(exc, AccountError) and exc.status == 402
    ):
        return ExitCode.QUOTA
    if isinstance(exc, MissingAPIKeyError | AccountError | SecretStoreError):
        return ExitCode.AUTH
    if isinstance(exc, EpubError | FormatError):
        return ExitCode.BAD_INPUT
    if isinstance(exc, ValueError):  # ConfigError, pydantic, refused values: fix the call
        return ExitCode.USAGE
    return ExitCode.ERROR


class _JsonOut:
    """``--json``: stdout carries only JSON Lines; human text goes to stderr meanwhile."""

    def __init__(self) -> None:
        # Progress comes from parallel chapter workers: one locked write per line, or two
        # objects could share a line.
        self._lock = threading.Lock()
        self.reset(enabled=False)

    def reset(self, *, enabled: bool) -> None:
        self.enabled = enabled
        self.stream: TextIO = sys.stdout  # taken before stdout is redirected to stderr
        self.data: Any = None
        self.error: dict[str, str] | None = None

    def emit(self, obj: dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False) + "\n"
        with self._lock:
            self.stream.write(line)
            self.stream.flush()

    def fail(self, kind: str, message: str) -> None:
        self.error = {"type": kind, "message": redact(message)}


_OUT = _JsonOut()


def _result(data: Any) -> None:
    """The ``data`` of the ``--json`` result line (models and dataclasses are dumped)."""
    from pydantic import TypeAdapter

    _OUT.data = TypeAdapter(Any).dump_python(data, mode="json")


# Progress texts are a fixed protocol the app translates (desktop/app/src/lib/jobs/progress.ts) and
# --json passes on as sent; a person at the terminal reads them in the CLI's language.
_PROGRESS_EN: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"cảnh (\d+)/(\d+)"), r"scene \1/\2"),
    (re.compile(r"học (\d+)/(\d+)"), r"learn \1/\2"),  # reference learn (ADR-0017)
    (
        re.compile(r"chờ giờ thấp điểm DeepSeek \(~(\d+) phút\)"),
        r"waiting for DeepSeek off-peak (~\1 min)",
    ),
    (re.compile(r"Đọc trước:"), "Read ahead:"),
    (re.compile(r"Dịch:"), "Translate:"),
    (re.compile(r"Soát xưng hô:"), "Pronoun fix:"),
    (re.compile(r"Biên tập:"), "Refine:"),
    (re.compile(r"Kiểm tra:"), "QA:"),
)


def about_usd(value: float) -> str:
    """An estimate in words."""
    return exact_usd(value) if 0 < value < 0.001 else f"~{exact_usd(value)}"


def exact_usd(value: float) -> str:
    """Money spent, or a cap: an amount too small for three decimals is not shown as nothing."""
    return "<0.001 USD" if 0 < value < 0.001 else f"{value:.3f} USD"


def cap_usd(value: float) -> str:
    """A spending cap: cents, unless they would hide part of a small one."""
    return exact_usd(value) if 0 < value < 0.1 else f"{value:.2f} USD"


def _progress_en(msg: str) -> str:
    for pattern, english in _PROGRESS_EN:
        msg = pattern.sub(english, msg)
    return msg


def _progress(frac: float, msg: str) -> None:
    if _OUT.enabled:
        _OUT.emit({"event": "progress", "fraction": round(frac, 4), "message": msg})
        return
    print(f"\r[{frac * 100:5.1f}%] {_progress_en(msg):<40}", end="", file=sys.stderr, flush=True)
    if frac >= 1.0:
        print(file=sys.stderr)


def _utf8_streams() -> None:
    """Write UTF-8 even when redirected: Windows would use its ANSI code page and fail on
    Vietnamese ("yomiflow list > out.txt"); a console already gets UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        reconfigure = getattr(stream, "reconfigure", None)
        if encoding != "utf8" and callable(reconfigure):
            reconfigure(encoding="utf-8")


def _say_error(message: str, *, newline: bool = False) -> None:
    """One error line for a person, in the CLI's language (ADR-0011); a leading newline ends
    a progress line first."""
    prefix = "\n" if newline else ""
    # redact(): a vendor reply quoted in an error may carry part of a key (defence in depth).
    print(f"{prefix}lỗi: {redact(message)}", file=sys.stderr)


def _say_warning(message: str, *, stream: TextIO | None = None) -> None:
    print(f"cảnh báo: {redact(message)}", file=stream or sys.stderr)


def _not_segmented(doc: str, missing: int, total: int) -> str:
    if not total:
        return f"{doc}: chương này thiếu hoặc không đọc được trong tệp sách nên sẽ không được dịch"
    return f"{doc}: {missing}/{total} chữ cái nằm ngoài mọi đoạn nên sẽ không được dịch"


def _final(command: str | None, code: int) -> dict[str, Any]:
    return {
        "event": "result",
        "ok": code == 0,
        "exit_code": code,
        "command": command,
        "data": _OUT.data,
        "error": _OUT.error,
    }


def _one_line(exc: BaseException) -> str:
    """A pydantic error as `field: reason; …` (its default text spans lines and links docs)."""
    from pydantic import ValidationError

    if isinstance(exc, ValidationError):
        return "; ".join(
            f"{'.'.join(map(str, e['loc'])) or 'giá trị'}: {e['msg']}" for e in exc.errors()
        )
    return str(exc) or type(exc).__name__
