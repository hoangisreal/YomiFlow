"""The library: import, reimport, remove and restore volumes, summaries, cost estimates."""

from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from pydantic import BaseModel

from yomiflow.content.epub.cover import has_cover
from yomiflow.engines.qa.checks import CHECKED_EVENT, run_qa
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import AlreadyImportedError, StoreError
from yomiflow.shared.errors import coded
from yomiflow.shared.source_lang import SourceLang
from yomiflow.usecases.config import Settings
from yomiflow.usecases.estimate import Estimate, estimate_volume
from yomiflow.usecases.library.importing import file_sha256, source_file
from yomiflow.usecases.library.numbers import forget_phase1, take_number
from yomiflow.usecases.library.reimport import ReimportReport, reimport_volume
from yomiflow.usecases.services.locks import _locked, volume_lock
from yomiflow.usecases.services.reference import _carry_reference
from yomiflow.usecases.services.translation import missing_allowed


class Imported(BaseModel):
    volume_id: int
    chapters: int
    segments: int
    source_lang: str = "en"  # what import detected or was told (ADR-0018)


def import_book(
    settings: Settings,
    path: Path,
    *,
    series: str = "",
    volume: int | None = None,
    title: str | None = None,
    encoding: str | None = None,
    source_name: str | None = None,
    source_lang: SourceLang | None = None,
) -> Imported:
    """Add a book (EPUB, TXT, or via Calibre) to the library; see ``library.importing``."""
    from yomiflow.usecases.library.importing import import_epub

    with open_db(settings.db_path) as conn:
        vid = import_epub(
            conn,
            path,
            books_dir=settings.books_dir,
            series=series,
            volume=volume,
            title=title,
            session_cap=settings.session_token_cap,
            encoding=encoding,
            source_name=source_name,
            source_lang=source_lang,
        )
    return _imported(settings, vid)


def _imported(settings: Settings, vid: int) -> Imported:
    with open_db(settings.db_path) as conn:
        return Imported(
            volume_id=vid,
            chapters=len(repo.list_chapters(conn, vid)),
            segments=len(repo.list_segments(conn, volume_id=vid)),
            source_lang=repo.get_volume(conn, vid).source_lang,
        )


def import_sample(settings: Settings) -> Imported:
    """Put the sample book on the shelf, or find the one that is there, wherever it was moved.

    Source text only: it goes in as any other book and waits for a real model.
    """
    from yomiflow.usecases.library.sample import write_sample

    with TemporaryDirectory(prefix="yomiflow-sample-") as tmp:
        book = write_sample(Path(tmp))
        digest = file_sha256(book)
        with open_db(settings.db_path) as conn:
            same = [v.id for v in repo.list_volumes(conn) if v.source_sha256 == digest]
        if same:
            return _imported(settings, same[0])
        try:
            return import_book(settings, book)
        except AlreadyImportedError as err:  # a second click was quicker
            return _imported(settings, err.volume_id)


class SeriesLine(Estimate):
    ordinal: int
    title: str


class SeriesEstimate(BaseModel):
    """Every active volume of a series, in order, and what the rest of it would cost."""

    series: str
    volumes: list[SeriesLine]
    total_usd: float | None  # None: a model without a known price
    minutes: float
    spent_usd: float  # already spent on the series (what --series-budget counts)


def estimate_series(settings: Settings, series_name: str) -> SeriesEstimate:
    with open_db(settings.db_path) as conn:
        series = repo.find_series(conn, series_name)
        if series is None:
            raise coded(
                StoreError(f"không có bộ truyện tên {series_name!r}"),
                "series_unknown",
                name=series_name,
            )
        lines = [
            SeriesLine(
                **estimate_volume(conn, settings, v.id).model_dump(),
                ordinal=v.ordinal,
                title=v.title,
            )
            for v in sorted(repo.list_volumes(conn, series_id=series.id), key=lambda v: v.ordinal)
        ]
        spent = repo.series_cost(conn, series.id)
    costs = [(e.phase1_usd, e.phase2_usd) for e in lines]
    priced = all(a is not None and b is not None for a, b in costs)
    return SeriesEstimate(
        series=series.name,
        volumes=lines,
        total_usd=sum((a or 0.0) + (b or 0.0) for a, b in costs) if priced else None,
        minutes=sum(e.phase1_minutes + e.phase2_minutes for e in lines),
        spent_usd=spent,
    )


def estimate(
    settings: Settings, volume_id: int, *, start_over: Literal["keep", "reread"] | None = None
) -> Estimate:
    """Cost/time guide for the rest of a volume (measured ratios, not a quote)."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        return estimate_volume(conn, settings, volume_id, start_over=start_over)


def remove_volume(settings: Settings, volume_id: int) -> repo.VolumeRow:
    """Archive a volume: hidden and locked, every row kept (ADR-0001).

    Under the volume lock: a run in another process (CLI) must not keep paying for, and
    writing into, a volume that disappeared under it; a held lock is a ``StoreError``.
    Returns the archived row.
    """
    with (
        volume_lock(settings, volume_id),
        open_db(settings.db_path) as conn,
        transaction(conn),
    ):
        repo.require_active(conn, volume_id)
        vol = repo.get_volume(conn, volume_id)
        # Archiving frees the number; restore reuses it.
        place = {"ordinal": vol.ordinal, "series_id": vol.series_id}
        repo.archive_volume(conn, volume_id)
        repo.add_event(conn, volume_id=volume_id, kind="removed", payload=place)
        return repo.get_volume(conn, volume_id)


def removed_volumes(settings: Settings) -> list[repo.VolumeRow]:
    """Archived volumes that ``restore_volume`` may bring back: removed, not replaced."""
    with open_db(settings.db_path) as conn:
        return [
            v
            for v in repo.list_volumes(conn, archived=True)
            if v.archived_at is not None
            and repo.latest_event(conn, volume_id=v.id, kind="replaced") is None
        ]


def restore_volume(settings: Settings, volume_id: int) -> repo.VolumeRow:
    """Bring a removed volume back, under its old number when that is still free.

    A volume a reimport replaced is not restored: its replacement holds the same book and
    every carried edit, so two active copies would split the work. For the same reason a
    volume whose book was imported again after it was removed stays archived.
    """
    with (
        volume_lock(settings, volume_id),
        open_db(settings.db_path) as conn,
        transaction(conn),
    ):
        vol = repo.get_volume(conn, volume_id)
        if vol.archived_at is None:
            raise coded(
                StoreError(f"tập {volume_id} không nằm trong mục Đã gỡ"),
                "volume_not_archived",
                volume=volume_id,
            )
        by = repo.latest_event(conn, volume_id=volume_id, kind="replaced")
        if by is not None:
            raise coded(
                StoreError(
                    f"tập {volume_id} đã được thay bằng tập {by['by']} (nhập lại); dùng tập đó"
                ),
                "volume_replaced",
                volume=volume_id,
                by=int(by["by"]),
            )
        active = repo.list_volumes(conn, series_id=vol.series_id)
        twin = next((v for v in active if v.source_sha256 == vol.source_sha256), None)
        if twin is not None:
            raise coded(
                StoreError(f"tập {twin.id} (T{twin.ordinal}) đã chứa đúng sách này; dùng tập đó"),
                "volume_twin",
                volume=twin.id,
                ordinal=twin.ordinal,
            )
        removed = repo.latest_event_row(conn, volume_id=volume_id, kind="removed")
        taken = {v.ordinal for v in active}
        was = int(removed.payload.get("ordinal") or 0) if removed else 0
        ordinal = max(taken, default=0) + 1 if was < 1 or was in taken else was
        lost = (
            removed is None
            or ordinal != was
            or repo.number_taken_since(
                conn, series_id=vol.series_id, ordinal=was, after_id=removed.id
            )
        )
        if lost:
            take_number(conn, series_id=vol.series_id, ordinal=ordinal)
        repo.unarchive_volume(conn, volume_id, ordinal=ordinal)
        repo.add_event(conn, volume_id=volume_id, kind="restored", payload={"ordinal": ordinal})
        if lost:  # its notebook entries went with its number (ADR-0028)
            forget_phase1(conn, volume_id)
        return repo.get_volume(conn, volume_id)


@_locked
def reimport(
    settings: Settings,
    volume_id: int,
    epub: Path | None = None,
    *,
    encoding: str | None = None,
    source_name: str | None = None,
    force: bool = False,
    source_lang: SourceLang | None = None,
) -> ReimportReport:
    """Re-segment a volume (stored source or a fixed book), carry translations, run QA."""
    with open_db(settings.db_path) as conn:
        report = reimport_volume(
            conn,
            volume_id,
            epub,
            books_dir=settings.books_dir,
            session_cap=settings.session_token_cap,
            encoding=encoding,
            source_name=source_name,
            force=force,
            source_lang=source_lang,
        )
        run_qa(conn, report.volume_id)
    _carry_reference(settings, volume_id, report.volume_id)
    return report


class UncoveredDocument(BaseModel):
    """A chapter file import could not fully turn into lines: its text stays in English."""

    doc: str
    missing: int  # letters outside every line
    total: int  # letters in the file; 0 = the file is missing or cannot be read


# Jobs that neither write lines nor check them: how they ended says nothing about the checks.
JOBS_WITHOUT_LINES = ("prescan", "compare", "reference-learn", "notebook-suggest", "caption")


class VolumeSummary(BaseModel):
    """What `yomiflow status` and GET /api/v1/volumes/{id} show; counted in SQL."""

    volume: repo.VolumeRow
    chapters: list[repo.ChapterRow]
    segments: int
    translated: int
    open_issues: int
    stale: int = 0  # old text after a failed re-translation: the app asks before exporting it
    dry_run: int = 0  # lines holding a --dry-run's echo (English): run through, not translated
    # Lines no model could translate when they are all that is missing and few enough for a run to
    # go on (too_many_failed): the book is done but for them. 0 while anything is left to try.
    left_out: int = 0
    cost: repo.CostSummary
    jobs: list[repo.JobRow]  # the last few
    # The last job that writes lines did not end well and nothing checked the volume since, so an
    # empty list of findings means "not looked at".
    checks_cut: bool = False
    running_job: int | None  # the web/sidecar job manager's running job, when known
    # Lines per chapter for the contents, so the page needs no list of every line.
    chapter_progress: list[repo.ChapterProgress] = []
    uncovered: list[UncoveredDocument] = []  # what `yomiflow import` warns about


class VolumeCard(repo.VolumeRow):
    """One book on the desktop shelf (ADR-0013): the volume plus what its cover and chip
    show, counted in SQL so the shelf needs no request per book."""

    segments: int
    translated: int
    open_issues: int
    exported: bool
    has_cover: bool
    series_position: int | None = None  # where the reader put the series on the shelf


def library(settings: Settings) -> list[VolumeCard]:
    with open_db(settings.db_path) as conn:
        rows = []
        positions = repo.series_positions(conn)
        for vol in repo.list_volumes(conn):
            total, done, issues = repo.volume_progress(conn, vol.id)
            exported = repo.event_since(conn, volume_id=vol.id, kind="export") is not None
            rows.append((vol, total, done, issues, exported))
    # Covers are looked up after the connection is closed: it reads zips, not the DB.
    return [
        VolumeCard(
            **vol.model_dump(),
            segments=total,
            translated=done,
            open_issues=issues,
            exported=exported,
            has_cover=has_cover(
                source_file(vol.source_path, settings.books_dir), vol.source_sha256
            ),
            series_position=positions.get(vol.series_id),
        )
        for vol, total, done, issues, exported in rows
    ]


def all_chapters(settings: Settings) -> list[repo.ChapterRow]:
    """The chapters of every volume in the library, for the app's quick search."""
    with open_db(settings.db_path) as conn:
        return repo.list_active_chapters(conn)


def duplicate_series(settings: Settings) -> list[list[repo.SeriesRow]]:
    with open_db(settings.db_path) as conn:
        return repo.duplicate_series(conn)


def volume_summary(
    settings: Settings, volume_id: int, *, running_job: int | None = None
) -> VolumeSummary:
    with open_db(settings.db_path) as conn:
        vol = repo.get_volume(conn, volume_id)
        total, done, issues = repo.volume_progress(conn, volume_id)
        dry_run = repo.count_dry_run(conn, volume_id)
        missing = total - done - dry_run
        tried = len(repo.last_failures(conn, volume_id)) if missing else 0
        wrote = repo.last_job(conn, volume_id=volume_id, but=JOBS_WITHOUT_LINES)
        checked = repo.latest_event_row(conn, volume_id=volume_id, kind=CHECKED_EVENT)
        return VolumeSummary(
            volume=vol,
            chapters=repo.list_chapters(conn, volume_id),
            segments=total,
            translated=done,
            open_issues=issues,
            stale=repo.count_stale(conn, volume_id),
            dry_run=dry_run,
            left_out=missing if 0 < missing <= min(tried, missing_allowed(total)) else 0,
            cost=repo.volume_cost(conn, volume_id),
            jobs=repo.list_jobs(conn, volume_id=volume_id, limit=5),
            checks_cut=wrote is not None
            and wrote.status != "done"
            and (checked is None or checked.created_at < (wrote.finished_at or wrote.started_at)),
            running_job=running_job,
            chapter_progress=repo.chapter_progress(conn, volume_id),
            uncovered=[
                UncoveredDocument.model_validate(doc)
                for doc in (
                    repo.latest_event(conn, volume_id=volume_id, kind="coverage") or {}
                ).get("documents", [])
            ],
        )
