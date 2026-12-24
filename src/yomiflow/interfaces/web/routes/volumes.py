"""The shelf: volumes, chapters, import, covers, what a run would cost."""

import sqlite3
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, Header, HTTPException, Response, UploadFile

from yomiflow.content.epub.cover import COVER_TYPES, read_cover
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.errors import http_error, job_running, store_call
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.uploads import save_upload
from yomiflow.usecases import pipeline, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.estimate import Estimate
from yomiflow.usecases.library.importing import source_file


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    @r.get("/volumes")
    def volumes() -> list[services.VolumeCard]:
        return services.library(settings)

    @r.get("/volumes/removed")
    def volumes_removed() -> list[repo.VolumeRow]:
        """Volumes removed from the shelf that can come back (not those a reimport replaced)."""
        return services.removed_volumes(settings)

    @r.post("/volumes/{vid}/restore")
    def volume_restore(vid: int) -> repo.VolumeRow:
        """Bring a removed volume back; 409 (coded) when it is not removed or is replaced."""
        return store_call(lambda: services.restore_volume(settings, vid))

    @r.get("/chapters")
    def chapters() -> list[repo.ChapterRow]:
        """Every active volume's chapters in one list, so quick search finds them all."""
        return services.all_chapters(settings)

    @r.post("/volumes/import", status_code=201)
    def volume_import(
        file: Annotated[UploadFile, File()],
        series: Annotated[str, Form()] = "",
        volume: Annotated[int | None, Form(ge=1, le=9999)] = None,
        title: Annotated[str | None, Form()] = None,
        encoding: Annotated[str | None, Form()] = None,
        source_lang: Annotated[Literal["auto", "en", "ja"], Form()] = "auto",
    ) -> services.Imported:
        """Add a book (EPUB, TXT; MOBI/AZW3/DOCX/FB2 via Calibre). 409 duplicate in the
        series, 413 too large, 422 not a usable book (``detail`` says why: encoding, DRM…).
        ``source_lang`` is the book's language; ``auto`` reads it from the book (ADR-0018)."""
        tmp = save_upload(settings.data_dir, file)
        try:
            return services.import_book(
                settings,
                tmp,
                series=series.strip(),
                volume=volume,
                title=title or None,
                encoding=encoding or None,
                source_name=file.filename or None,
                source_lang=None if source_lang == "auto" else source_lang,
            )
        except (EpubError, FormatError) as err:
            raise http_error(422, err) from None
        except StoreError as err:
            raise http_error(409, err) from None
        except sqlite3.IntegrityError:
            # Another import took the same series or volume number between the checks and
            # the write; SQLite's own text ("UNIQUE constraint failed: …") means nothing here.
            detail = "sách hoặc số tập này vừa được nhập ở nơi khác; tải lại thư viện rồi thử lại"
            raise http_error(409, None, detail, "import_conflict") from None
        finally:
            tmp.unlink(missing_ok=True)

    @r.delete("/volumes/{vid}")
    def volume_remove(vid: int) -> repo.VolumeRow:
        """Archive the volume (hidden and locked; nothing is deleted); 409 while a job runs."""
        if manager.running(vid):
            raise job_running()
        return store_call(lambda: services.remove_volume(settings, vid))

    @r.get("/volumes/{vid}/estimate")
    def volume_estimate(vid: int) -> Estimate:
        """Cost/time guide for what is left (measured ratios, not a quote)."""
        return store_call(lambda: services.estimate(settings, vid))

    @r.get("/volumes/{vid}/plan")
    def volume_plan(
        vid: int,
        mode: pipeline.RunMode = "pipeline",
        start_over: services.StartOver | None = None,
    ) -> pipeline.PipelinePlan:
        """What the one-button run (or, with ``start_over``, translating the volume again from
        nothing) will cost (a range), take and stop at; ask once from it,
        then start job kind ``pipeline`` (or ``auto`` in automatic mode, ADR-0025). ``ready``
        false: send the reader to Settings first."""
        return store_call(lambda: pipeline.plan(settings, vid, mode=mode, start_over=start_over))

    @r.get("/volumes/{vid}/step-costs")
    def volume_step_costs(vid: int) -> list[pipeline.StepCost]:
        """What each step has cost this volume so far."""

        def costs() -> list[pipeline.StepCost]:
            with open_db(settings.db_path) as conn:
                repo.get_volume(conn, vid)  # 404 for an unknown id
            return pipeline.step_costs(settings, vid)

        return store_call(costs)

    @r.get("/volumes/{vid}")
    def volume(vid: int) -> services.VolumeSummary:
        return store_call(
            lambda: services.volume_summary(settings, vid, running_job=manager.running(vid))
        )

    @r.get(
        "/volumes/{vid}/cover",
        response_class=Response,
        responses={200: {"content": {t: {} for t in sorted(set(COVER_TYPES.values()))}}},
    )
    def volume_cover(vid: int, if_none_match: Annotated[str | None, Header()] = None) -> Response:
        """The cover image from the volume's own EPUB (raster only, never SVG); 404 when the
        book has none. The source hash is the ETag, so a reimported book gets a fresh cover."""

        def read() -> repo.VolumeRow:
            with open_db(settings.db_path) as conn:
                return repo.get_volume(conn, vid)

        vol = store_call(read)
        etag = f'"{vol.source_sha256}"'
        headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
        if if_none_match == etag:
            return Response(status_code=304, headers=headers)
        found = read_cover(source_file(vol.source_path, settings.books_dir), vol.source_sha256)
        if found is None:
            raise HTTPException(404, "cover")
        data, kind = found
        return Response(data, media_type=kind, headers=headers)
