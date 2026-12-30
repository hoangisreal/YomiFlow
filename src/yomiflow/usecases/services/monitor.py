"""What a run did, call by call: for the Monitor screen, and as a report to attach to an issue."""

from __future__ import annotations

import logging
import platform
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel

from yomiflow import __version__
from yomiflow.infra.llm.profiles import PRESETS
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.usecases.config import Settings
from yomiflow.usecases.services.compare import COMPARE_PURPOSE
from yomiflow.usecases.services.exports import SavedExport, save_to_downloads

logger = logging.getLogger(__name__)

SERIES_JOBS = ("series-queue", "series-auto")  # one job that moves from volume to volume
REPORT_CALLS = 100
REPORT_LOG_LINES = 400
_LOG_TAIL_BYTES = 2_000_000


class JobPage(BaseModel):
    jobs: list[repo.JobRow]  # newest first
    has_more: bool


class JobCall(repo.CallRow):
    step: str  # as in the breakdown per step


class CallPage(BaseModel):
    calls: list[JobCall]  # newest first
    has_more: bool
    totals: repo.CallTotals  # of the whole run, not of this page


class FailedLine(BaseModel):
    segment_id: int
    chapter: str
    source: str
    has_old_text: bool  # a start-over could not replace the translation it had
    tries: list[repo.TryRow]  # newest first


def step_of(purpose: str) -> str:
    """The step a model call belongs to (``RunDetails.tsx`` names it), from its purpose."""
    if purpose.startswith(COMPARE_PURPOSE):
        return "compare"  # before the others: a comparison's calls are named compare.translate.*
    if purpose.startswith("prescan."):
        return "prescan"
    if purpose == "translate.pronoun_fix":
        return "pronoun-fix"
    if purpose in {"translate.refine", "translate.review"}:
        return "refine"
    if purpose == "translate.redo":
        return "redo"
    if purpose.startswith("review."):
        return "review"
    if purpose.startswith("reference."):
        return "learn"
    if purpose.startswith("notebook."):
        return "suggest"
    return "translate"


def job_history(settings: Settings, *, before_id: int | None = None, limit: int = 50) -> JobPage:
    with open_db(settings.db_path) as conn:
        jobs, more = repo.job_page(conn, before_id=before_id, limit=limit)
    return JobPage(jobs=jobs, has_more=more)


def job_calls(
    settings: Settings,
    job_id: int,
    *,
    failed: bool = False,
    before_id: int | None = None,
    limit: int = 100,
) -> CallPage:
    """The model calls made while a job ran on its volume (on its series, for a queue)."""
    with open_db(settings.db_path) as conn:
        job = repo.get_job(conn, job_id)
        whole = job.kind in SERIES_JOBS
        calls, more = repo.calls_of_job(
            conn, job, whole_series=whole, failed=failed, before_id=before_id, limit=limit
        )
        totals = repo.call_totals(conn, job, whole_series=whole)
    return CallPage(
        calls=[JobCall(**c.model_dump(), step=step_of(c.purpose)) for c in calls],
        has_more=more,
        totals=totals,
    )


def failed_lines(settings: Settings, volume_id: int) -> list[FailedLine]:
    """Lines of a volume no model could translate, each with its newest tries and why they
    were refused."""
    with open_db(settings.db_path) as conn:
        repo.get_volume(conn, volume_id)  # NotFoundError for an unknown id
        ids = sorted(repo.last_failures(conn, volume_id))
        if not ids:
            return []
        wanted = set(ids)
        segments = [s for s in repo.list_segments(conn, volume_id=volume_id) if s.id in wanted]
        chapters = {c.id: c.title or str(c.ordinal) for c in repo.list_chapters(conn, volume_id)}
        kept = repo.get_translations(conn, ids)
        tries = repo.failed_tries(conn, ids)
    return [
        FailedLine(
            segment_id=s.id,
            chapter=chapters.get(s.chapter_id, ""),
            source=s.source_text,
            has_old_text=s.id in kept,
            tries=tries.get(s.id, []),
        )
        for s in segments
    ]


def logs_dir(settings: Settings) -> Path:
    folder = settings.data_dir.resolve() / "logs"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


# ------------------------------------------------------------------ report for an issue
# The report is public, so it prints only what is known to be safe: numbers, codes, places in
# this app's code, and phrases listed here. Free text is never filtered and printed: a vendor's
# or a check's message can hold any part of the book, and a filter always misses a form of it.
_LOG_HEAD = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d{3}) (WARNING|ERROR|CRITICAL|INFO|DEBUG) "
    r"([\w.]+)(?::(\d+))?: "
)
_FRAME = re.compile(r'^  File "(?:.*[\\/])?([\w.-]+\.py)", line (\d+), in ([\w<>.]+)$')
_EXCEPTION = re.compile(
    r"^((?:[a-z_]\w*\.)*[A-Z]\w*(?:Error|Exception|Interrupt|Timeout|Exit))(?::|$)"
)
_HTTP = re.compile(r"\bHTTP (\d{3})\b")
_CODE = re.compile(r"[a-z][a-z0-9_]*")
_MODEL = re.compile(r"[\w.-]+(?:/[\w.-]+)?(?::[\w.-]+)?")
_COUNTER = re.compile(r"\d+/\d+")
# Why a line was refused, in the app's own words (engines/lines.py, translate/, placeholder.py).
_REASONS = (
    "thiếu đoạn này",
    "còn tiếng Anh",
    "còn sót",
    "trống",
    "câu meta",
    "cắt cụt",
    "bị cắt ở giới hạn token",
    "không dịch câu nào",
    "không có dòng [n]",
    "bị từ chối",
    "thất bại sau nhiều lần thử",
    "model dự phòng",
    "unknown placeholder",
    "duplicate placeholder",
    "missing t",
    "unclosed",
    "wrong placeholder",
    "enclosing placeholder",
    "must be written as",
    "QA kém hơn bản nháp",
)


def _refusal(reason: str) -> str:
    """The listed phrases a refusal holds; the rest of it can be the reply itself."""
    low = reason.casefold()
    return ", ".join(r for r in _REASONS if r.casefold() in low) or "other"


def _model(settings: Settings, provider: str, model: str) -> str:
    """A model of a built-in provider; a custom one can be a file path or any other name."""
    profile = settings.providers.get(provider)
    if provider not in PRESETS or (profile is not None and profile.is_local):
        return "local" if profile is not None and profile.is_local else "custom"
    return f"{provider}:{model}" if _MODEL.fullmatch(model) else provider


def _log_lines(folder: Path, since: str, until: str) -> list[str]:
    """Where the app logged warnings and errors between two local times, with the exception and
    the frames of each traceback. No message: those name books and quote replies."""
    out: list[tuple[str, str]] = []
    for path in sorted(folder.glob("*.log*")):
        try:
            with path.open("rb") as fh:
                fh.seek(max(0, path.stat().st_size - _LOG_TAIL_BYTES))
                text = fh.read().decode("utf-8", errors="replace")
        except OSError as err:
            logger.warning("không đọc được %s: %s", path.name, err)
            continue
        at, keep = "", False
        for line in text.splitlines():
            if head := _LOG_HEAD.match(line):
                at, level, name, number = head.groups()
                keep = since <= at <= until and level in {"WARNING", "ERROR", "CRITICAL"}
                if keep:
                    out.append((at, f"{at} {level} {name}" + (f":{number}" if number else "")))
            elif not keep:
                continue
            elif frame := _FRAME.match(line):
                out.append((at, f"  {frame[1]}:{frame[2]} {frame[3]}"))
            elif error := _EXCEPTION.match(line):
                out.append((at, f"  {error[1]}"))
    out.sort(key=lambda x: x[0])  # stable: a traceback stays under its first line
    return [line for _at, line in out[-REPORT_LOG_LINES:]]


def _local(at: str) -> str:
    """A database time (UTC) as the log file writes it (local)."""
    return datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M:%S,%f")[:23]


def _call_line(settings: Settings, c: repo.CallRow) -> str:
    http = _HTTP.search(c.error_detail or "")
    return (
        f"{c.created_at} {c.purpose} {_model(settings, c.provider, c.model)} "
        f"in={c.input_tokens} cached={c.cache_hit_tokens} out={c.output_tokens} "
        f"reasoning={c.reasoning_tokens} ms={c.latency_ms} tries={c.attempts} "
        f"error={c.error_code or ('yes' if c.error else '-')}" + (f" {http[0]}" if http else "")
    )


def report_text(settings: Settings, job_id: int) -> str:
    """A run in plain text for a bug report: versions, steps, calls, errors. Holds no key, no
    text of the book, and no name of a book, person or folder."""
    page = job_calls(settings, job_id, limit=REPORT_CALLS)
    failed = job_calls(settings, job_id, failed=True, limit=REPORT_CALLS)
    with open_db(settings.db_path) as conn:
        job = repo.get_job(conn, job_id)
        steps, _more = repo.list_job_log(conn, job_id, limit=200)
        now = str(conn.execute("SELECT strftime('%Y-%m-%dT%H:%M:%fZ', 'now')").fetchone()[0])
        why = Counter(map(_refusal, repo.last_failures(conn, job.volume_id).values()))
    data = {k: v for k, v in job.outcome_data.items() if isinstance(v, int)}
    code = str(job.outcome_data.get("error_code") or "")
    totals = page.totals
    origin = "installed app" if getattr(sys, "frozen", False) else "source"
    parts: list[tuple[str, list[str]]] = [
        (
            f"YomiFlow {__version__}",
            [
                f"system: {platform.platform()} {platform.machine()}",
                f"python: {platform.python_version()}, {origin}",
                f"job: {job.id} {job.kind} {job.status} {job.progress:.0%}",
                f"time: {job.started_at} - {job.finished_at or 'running'}",
                f"outcome: {job.outcome or '-'} "
                f"{code if _CODE.fullmatch(code) else ''} {data or ''}".rstrip(),
                f"calls: {totals.calls}, failed {totals.failed}, in {totals.input_tokens}, "
                f"cached {totals.cache_hit_tokens}, out {totals.output_tokens}, "
                f"reasoning {totals.reasoning_tokens}, ${totals.cost_usd:.4f}",
            ],
        ),
        ("Failed calls", [_call_line(settings, c) for c in reversed(failed.calls)]),
        ("Lines without a translation", [f"{n} x {reason}" for reason, n in why.most_common()]),
        ("Last calls", [_call_line(settings, c) for c in reversed(page.calls)]),
        (
            "Progress (step, then position in it)",
            [f"{e.at} {e.progress:.0%} {' '.join(_COUNTER.findall(e.message))}" for e in steps],
        ),
        (
            "Warnings and errors logged (time, level, place in the code)",
            _log_lines(logs_dir(settings), _local(job.started_at), _local(job.finished_at or now)),
        ),
    ]
    return "\n".join(
        f"== {title}\n" + "\n".join(rows or ["(none)"]) + "\n" for title, rows in parts
    )


def save_report(settings: Settings, job_id: int) -> SavedExport:
    """Write the report of a run into Downloads, for the user to read before sharing it."""
    text = report_text(settings, job_id)
    return save_to_downloads(f"YomiFlow-report-{job_id}.txt", text.encode("utf-8"))
