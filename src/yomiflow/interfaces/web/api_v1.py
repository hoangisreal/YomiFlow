"""JSON API v1 shared by the desktop sidecar and ``yomiflow serve`` (ADR-0011).

Routes stay thin: every rule lives in ``services``. Secrets are write-only (ADR-0010): a
key is accepted by ``PUT .../secret`` and never sent back, only ``{configured, source, last4}``.
Status codes: 404 unknown id · 409 not possible in the current state · 423 vault locked ·
403 wrong master password · 429 an unlock is already running · 503 secret store failure.
"""

import asyncio
import os
import re
import sqlite3
import tempfile
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    APIRouter,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import (
    http_exception_handler,
    request_validation_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from yomiflow import __version__
from yomiflow.content.bible.model import Bible, GlossaryEntry
from yomiflow.content.bible.xungho import AddressStyle, Relation
from yomiflow.content.epub.book import EpubError
from yomiflow.content.epub.cover import COVER_TYPES, read_cover
from yomiflow.content.epub.style import MAX_FONT_BYTES, ExportStyle, FontFamilyInfo
from yomiflow.content.formats.errors import FormatError
from yomiflow.engines.align.reader import MAX_REFERENCE_BYTES
from yomiflow.engines.translate.reviewer import ReviewReportView
from yomiflow.infra.secrets.backend import BackendChoiceNeeded, VaultLocked
from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.secrets.vault import WrongPasswordError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.infra.system import opener
from yomiflow.interfaces.web.jobs import (
    CompareSpec,
    JobKind,
    JobManager,
    JobWatcher,
    LineSelection,
    UnknownJobError,
    start_checked,
    start_series_queue,
)
from yomiflow.interfaces.web.opds import OpdsShare, SharingError, SharingView
from yomiflow.shared.errors import Param, code_of, coded
from yomiflow.usecases import pipeline, services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.estimate import Estimate
from yomiflow.usecases.library.importing import source_file

SSE_POLL_S = 0.5
SSE_HEARTBEAT_S = 15.0
SSE_RETRY_MS = 3000


# No length constraints here: FastAPI's 422 body echoes the rejected ``input``, which would send
# the key back to the WebView. Lengths are checked in services, whose errors name no value.
class SecretBody(BaseModel):
    value: str


class PasswordBody(BaseModel):
    password: str


class SetupBody(BaseModel):
    backend: Literal["keyring", "vault", "session"] | None = None
    password: str | None = None


def _http(
    status: int,
    err: BaseException | None,
    detail: str | None = None,
    code: str | None = None,
    **params: Param,
) -> HTTPException:
    """An HTTP error that also names what went wrong as a stable code the app translates
    (ADR-0011): the code ``coded`` put on ``err`` wins over the ``code``/``params`` given here."""
    exc = HTTPException(status, detail if detail is not None else str(err))
    found = code_of(err) if err is not None else None
    if found is not None:
        return coded(exc, found[0], **found[1])
    return coded(exc, code, **params) if code else exc


def _job_running() -> HTTPException:
    return _http(409, None, "đang có job chạy cho tập này", "job_running")


def _not_found(err: NotFoundError) -> HTTPException:
    return _http(404, err, f"không tìm thấy: {err}", "not_found", what=str(err))


class LinkBody(BaseModel):
    url: str = Field(max_length=2048)


def _opened(fn: Callable[[], None]) -> None:
    try:
        _call(fn)
    except OSError as err:  # no xdg-open, no default browser...
        raise _http(503, err, f"không mở được: {err}", "open_failed", reason=str(err)) from None


def _call[T](fn: Callable[[], T]) -> T:
    """Map typed service errors to HTTP statuses; messages name entries, never values."""
    try:
        return fn()
    except NotFoundError as err:
        raise _not_found(err) from None
    except services.SettingsBusyError as err:
        raise _http(409, err) from None
    except services.SecretBusyError as err:
        raise _http(429, err) from None
    except services.SecretActionError as err:
        raise _http(409, err) from None
    except WrongPasswordError:
        raise _http(403, None, "sai mật khẩu chủ", "wrong_master_password") from None
    except VaultLocked as err:
        raise _http(423, err) from None
    except BackendChoiceNeeded as err:
        detail = f"{err}; chọn vault hoặc session"
        raise _http(409, err, detail, "secret_backend_choice") from None
    except SecretStoreError as err:
        detail = f"kho bí mật lỗi: {err}"
        raise _http(503, err, detail, "secret_store_failed", reason=str(err)) from None
    except ValueError as err:
        raise _http(422, err) from None


class JobBody(BaseModel):
    kind: JobKind
    scene_id: int | None = None  # kind == "scene"
    characters: list[str] = []  # kind == "bible-retranslate": character ids whose entry changed
    # kind == "segments": the lines to translate again — picked ids and/or every line with an
    # open QA issue of this code; ``note`` tells the model why (default: the QA findings).
    segment_ids: Annotated[list[int], Field(max_length=services.MAX_REDO_LINES)] = []
    issue: str | None = None
    note: Annotated[str, Field(max_length=500)] = ""
    # kind == "pipeline": stop after reading ahead so the reader checks the characters first
    review_characters: bool = False


class PendingDismissBody(BaseModel):
    characters: list[str]  # the ``pending_characters`` the page showed


class StylePresetBody(BaseModel):
    text: Annotated[str, Field(max_length=8000)]


class PresetApplyBody(BaseModel):
    revision: str  # from GET .../bible
    mode: Literal["replace", "append"] = "replace"


class ProbeBody(BaseModel):
    model: str | None = None  # "provider:model"; default the translate model


class ReplaceBody(BaseModel):
    query: services.ReplaceQuery
    segment_ids: list[int]  # lines picked from the preview
    lock: bool = False  # write them as locked hand edits (default: they stay as they were)


class QueueBody(BaseModel):
    # What the whole series may have cost, every run included (None: only the volume cap).
    # There is no auto-approve here: the stop for notebook review is the point (ADR-0021).
    budget_usd: Annotated[float | None, Field(gt=0, le=100_000)] = None


class JobStarted(BaseModel):
    job_id: int
    already_running: bool  # one job per volume: the running one is returned instead


def _store_call[T](fn: Callable[[], T]) -> T:
    try:
        return fn()
    except NotFoundError as err:
        raise _not_found(err) from None
    except UnknownJobError as err:
        raise _http(422, err) from None
    except StoreError as err:  # archived volume, lock held by another run
        raise _http(409, err) from None


class QaRuleBody(BaseModel):
    on: bool


class KeepBody(BaseModel):
    phrase: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class RouteBody(BaseModel):
    models: list[str]  # "provider:model", first = primary, then the fallback chain in order


def _route_call[T](fn: Callable[[], T]) -> T:
    try:
        return _store_call(fn)
    except services.RouteError as err:
        raise _http(409, err) from None
    except ValueError as err:
        raise _http(422, err) from None


def _edit_call[T](fn: Callable[[], T]) -> T:
    """Like ``_store_call``, plus 422 for text the book cannot take (broken placeholders)."""
    try:
        return _store_call(fn)
    except ValueError as err:
        raise _http(422, err) from None


class BibleBody(BaseModel):
    bible: Bible
    revision: str  # from GET .../bible; 409 if the bible changed since


class AddressBody(BaseModel):
    key: str  # AddressRow.key
    relation: Relation
    revision: str  # from GET .../bible/address; 409 if the bible changed since


class StyleBody(BaseModel):
    address_style: AddressStyle  # modern light novel or classic novel convention
    revision: str  # from GET .../bible; 409 if the bible changed since


class ExamplesBody(BaseModel):
    # Candidate ids in the order to show them; null = pick automatically, [] = no examples.
    ids: Annotated[list[str], Field(max_length=20)] | None
    revision: str  # from GET .../reference/examples; 409 if the bible changed since


class ReferenceRemoved(BaseModel):
    removed: bool


class SegmentBody(BaseModel):
    text: str


class TranslatorNotesBody(BaseModel):
    enabled: bool
    revision: str  # from GET .../bible; 409 if the bible changed since


class NoteBody(BaseModel):
    text: str  # the translator's note; empty removes it


class CompareBody(BaseModel):
    route_a: Annotated[str, Field(max_length=300)]  # "provider:model"
    route_b: Annotated[str, Field(max_length=300)]
    # This comparison's own cap in USD, on top of the volume's (the confirm dialog's figure).
    budget_usd: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)] | None = None


class PickBody(BaseModel):
    # The comparison shown on the page (a newer one may have started since); bounded so an id
    # SQLite cannot hold is a 422, not a 500.
    run_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    choice: services.CompareChoice


class ExportBody(BaseModel):
    title: str | None = None  # Vietnamese title written into the book's metadata
    # Stale segments (old text after a failed re-translation) refuse the export (409) unless
    # the user confirmed shipping them.
    allow_stale: bool = False
    # Keep each English body paragraph above its Vietnamese translation (separate file name).
    bilingual: bool = False
    # Optional font & typography choices (ADR-0022); None uses settings.export_style.
    style: ExportStyle | None = None


MAX_UPLOAD = 512 << 20  # bytes; real light-novel EPUBs are far smaller


def _save_upload(
    data_dir: Path, file: UploadFile, *, limit: int = MAX_UPLOAD, code: str = "file_too_large"
) -> Path:
    """Copy an upload to a temp file in the data dir, stopping at ``limit`` (413)."""
    data_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=data_dir, suffix=".upload")
    path = Path(name)
    copied = 0
    try:
        with os.fdopen(fd, "wb") as tmp:
            while chunk := file.file.read(1 << 20):
                copied += len(chunk)
                if copied > limit:  # a lying Content-Length must not fill the disk
                    break
                tmp.write(chunk)
    except BaseException:
        # Closed first (Windows cannot delete an open file); a full disk keeps no partial copy.
        path.unlink(missing_ok=True)
        raise
    if copied > limit:
        path.unlink(missing_ok=True)
        detail = f"tệp quá lớn (giới hạn {limit >> 20} MB)"
        raise _http(413, None, detail, code, mb=limit >> 20)
    return path


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


def router(settings: Settings, manager: JobManager, sharing: OpdsShare | None = None) -> APIRouter:
    r = APIRouter(prefix="/api/v1", tags=["v1"])
    share = sharing or OpdsShare(settings.out_dir, settings.opds_port)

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
        return _store_call(lambda: services.restore_volume(settings, vid))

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
        tmp = _save_upload(settings.data_dir, file)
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
            raise _http(422, err) from None
        except StoreError as err:
            raise _http(409, err) from None
        except sqlite3.IntegrityError:
            # Another import took the same series or volume number between the checks and
            # the write; SQLite's own text ("UNIQUE constraint failed: …") means nothing here.
            detail = "sách hoặc số tập này vừa được nhập ở nơi khác; tải lại thư viện rồi thử lại"
            raise _http(409, None, detail, "import_conflict") from None
        finally:
            tmp.unlink(missing_ok=True)

    @r.delete("/volumes/{vid}")
    def volume_remove(vid: int) -> repo.VolumeRow:
        """Archive the volume (hidden and locked; nothing is deleted); 409 while a job runs."""
        if manager.running(vid):
            raise _job_running()
        return _store_call(lambda: services.remove_volume(settings, vid))

    @r.get("/volumes/{vid}/estimate")
    def volume_estimate(vid: int) -> Estimate:
        """Cost/time guide for what is left (measured ratios, not a quote)."""
        return _store_call(lambda: services.estimate(settings, vid))

    @r.get("/volumes/{vid}/plan")
    def volume_plan(vid: int) -> pipeline.PipelinePlan:
        """What the one-button run will cost (a range), take and stop at; ask once from it,
        then start job kind ``pipeline``. ``ready`` false: send the reader to Settings first."""
        return _store_call(lambda: pipeline.plan(settings, vid))

    @r.get("/volumes/{vid}/step-costs")
    def volume_step_costs(vid: int) -> list[pipeline.StepCost]:
        """What each step has cost this volume so far."""

        def costs() -> list[pipeline.StepCost]:
            with open_db(settings.db_path) as conn:
                repo.get_volume(conn, vid)  # 404 for an unknown id
            return pipeline.step_costs(settings, vid)

        return _store_call(costs)

    @r.get("/volumes/{vid}")
    def volume(vid: int) -> services.VolumeSummary:
        return _store_call(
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

        vol = _store_call(read)
        etag = f'"{vol.source_sha256}"'
        headers = {"Cache-Control": "private, max-age=86400", "ETag": etag}
        if if_none_match == etag:
            return Response(status_code=304, headers=headers)
        found = read_cover(source_file(vol.source_path, settings.books_dir), vol.source_sha256)
        if found is None:
            raise HTTPException(404, "cover")
        data, kind = found
        return Response(data, media_type=kind, headers=headers)

    @r.post("/volumes/{vid}/jobs")
    def job_start(vid: int, body: JobBody) -> JobStarted:
        """409 for an archived volume or when a model the job needs is not connected yet."""
        job_id, created = _store_call(
            lambda: start_checked(
                manager,
                settings,
                vid,
                body.kind,
                scene_id=body.scene_id,
                chars=",".join(body.characters),
                lines=LineSelection(tuple(body.segment_ids), body.issue, body.note),
                review_characters=body.review_characters,
            )
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/volumes/{vid}/compare/plan")
    def compare_plan(
        vid: int,
        route_a: Annotated[str, Query(max_length=300)],
        route_b: Annotated[str, Query(max_length=300)],
    ) -> pipeline.ComparePlan:
        """What comparing two models on the sample chapter costs (ADR-0020); 422 for a bad,
        free or repeated model."""
        return _edit_call(lambda: pipeline.compare_plan(settings, vid, route_a, route_b))

    @r.post("/volumes/{vid}/compare")
    def compare_start(vid: int, body: CompareBody) -> JobStarted:
        """Start a ``compare`` job: the sample chapter by both models, stored apart from the
        volume's translations. 422 for a bad/free/identical pair, 409 when a model is not
        connected or the volume is archived."""
        spec = CompareSpec(body.route_a, body.route_b, body.budget_usd)
        job_id, created = _edit_call(
            lambda: start_checked(manager, settings, vid, "compare", compare=spec)
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/volumes/{vid}/compare")
    def compare_get(vid: int) -> services.CompareState:
        """The latest comparison, sides labelled A/B only until a pick; plus the series' last
        verdict (which model the reader preferred)."""
        return _store_call(lambda: services.compare_state(settings, vid))

    @r.post("/volumes/{vid}/compare/pick")
    def compare_pick(vid: int, body: PickBody) -> services.CompareVerdict:
        """Record the pick (an event), then reveal each side's model and cost. The first pick
        of a run stands; 404 for a run of another volume."""
        return _store_call(lambda: services.pick_compare(settings, vid, body.run_id, body.choice))

    @r.get("/series/{series_id}/queue/plan")
    def series_queue_plan(series_id: int) -> pipeline.QueuePlan:
        """What "translate whole series" has left: volumes, cost range, readiness."""
        return _store_call(lambda: pipeline.queue_plan(settings, series_id))

    @r.post("/series/{series_id}/queue")
    def series_queue(series_id: int, body: QueueBody) -> JobStarted:
        """Translate the series volume by volume (job kind ``series-queue``), stopping at the
        first notebook not yet approved. 409 when a volume of the series runs a job or a model
        is not connected; while it runs, volume jobs of the series get 409 too."""
        job_id, created = _store_call(
            lambda: start_series_queue(manager, settings, series_id, body.budget_usd)
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/jobs/{job_id}")
    def job(job_id: int) -> repo.JobRow:
        def read() -> repo.JobRow:
            with open_db(settings.db_path) as conn:
                return repo.get_job(conn, job_id)

        return _store_call(read)

    @r.post("/jobs/{job_id}/stop")
    def job_stop(job_id: int) -> repo.JobRow:
        """Asks the job to stop at its next checkpoint; the row turns ``cancelled`` later. A job
        that another window runs is asked too; 409 when it cannot be (``job_other_window``) or
        when the job has ended but its result cannot be written yet (``job_not_saved``)."""
        return _store_call(lambda: manager.stop(job_id))

    @r.get("/volumes/{vid}/route")
    def route(vid: int) -> services.RouteView:
        return _route_call(lambda: services.route_view(settings, vid))

    @r.put("/volumes/{vid}/route")
    def route_put(vid: int, body: RouteBody) -> services.RouteView:
        """Switch the running job's models from its next scene on (ADR-0008); 409 when no
        translate-like job of this volume runs in this process."""
        return _route_call(lambda: services.switch_route(settings, vid, body.models))

    @r.get("/volumes/{vid}/bible")
    def bible(vid: int) -> services.BibleView:
        return _store_call(lambda: services.bible_view(settings, vid))

    @r.put("/volumes/{vid}/bible")
    def bible_put(vid: int, body: BibleBody) -> services.BibleSaved:
        """Replace the series bible; start a ``bible-retranslate`` job with the returned
        ``changed_characters`` to bring already translated scenes in line. 422 for duplicate
        ids/codes or edges to unknown characters."""
        return _edit_call(
            lambda: services.replace_bible(settings, vid, body.bible, revision=body.revision)
        )

    @r.post("/volumes/{vid}/reference", status_code=201)
    def reference_add(vid: int, file: Annotated[UploadFile, File()]) -> services.ReferenceView:
        """Align the user's own Vietnamese translation of this volume (EPUB or TXT, from their
        disk). Nothing goes to a model here; the file's paragraphs stay in the data folder.
        404 unknown volume, 409 removed volume, 413 too large, 422 not a usable or matching
        translation (``code`` says which)."""

        def check_active() -> None:
            with open_db(settings.db_path) as conn:
                repo.require_active(conn, vid)

        _store_call(check_active)
        tmp = _save_upload(
            settings.data_dir, file, limit=MAX_REFERENCE_BYTES, code="reference_too_large"
        )
        try:
            return _store_call(
                lambda: services.add_reference(settings, vid, tmp, name=file.filename or None)
            )
        except (EpubError, FormatError) as err:
            found = code_of(err)
            status = 413 if found and found[0] == "reference_too_large" else 422
            raise _http(status, err) from None
        finally:
            tmp.unlink(missing_ok=True)

    @r.get("/volumes/{vid}/reference")
    def reference(vid: int) -> services.ReferenceView | None:
        """The stored alignment's numbers and what learning from it would cost; null = none."""
        return _store_call(lambda: services.reference_view(settings, vid))

    @r.delete("/volumes/{vid}/reference")
    def reference_remove(vid: int) -> ReferenceRemoved:
        """Delete the stored alignment (what was learnt stays in the notebook)."""
        return ReferenceRemoved(
            removed=_store_call(lambda: services.remove_reference(settings, vid))
        )

    @r.get("/volumes/{vid}/reference/examples")
    def reference_examples(vid: int) -> services.ExamplesView:
        """Passages that could serve as style examples, and the series' current ones; 409
        (``reference_missing``) without a reference translation."""
        return _store_call(lambda: services.style_examples(settings, vid))

    @r.put("/volumes/{vid}/reference/examples")
    def reference_examples_put(vid: int, body: ExamplesBody) -> services.BibleSaved:
        """Set the series' style examples (sent to the model with every translated scene)."""
        return _edit_call(
            lambda: services.set_style_examples(settings, vid, ids=body.ids, revision=body.revision)
        )

    @r.get("/volumes/{vid}/bible/address")
    def address(vid: int) -> services.AddressReview:
        """Address edges to review: unsure ones first, then the pairs that talk most. 422 when
        the user's xungho.toml is broken (the message says where)."""
        return _edit_call(lambda: services.address_review(settings, vid))

    @r.put("/volumes/{vid}/bible/address")
    def address_put(vid: int, body: AddressBody) -> services.RelationSaved:
        """Set one edge's relation; the rule table picks the words. 409 if the bible changed
        since ``revision``, 422 for an unknown edge key."""
        return _edit_call(
            lambda: services.set_edge_relation(
                settings, vid, body.key, body.relation, revision=body.revision
            )
        )

    @r.put("/volumes/{vid}/bible/style")
    def style_put(vid: int, body: StyleBody) -> services.StyleSaved:
        """Switch the address convention; every rule-decided pair is re-derived. 409 if the
        bible changed since ``revision``."""
        return _store_call(
            lambda: services.set_address_style(
                settings, vid, body.address_style, revision=body.revision
            )
        )

    @r.put("/volumes/{vid}/bible/translator-notes")
    def translator_notes_put(vid: int, body: TranslatorNotesBody) -> services.TranslatorNotesSaved:
        """Turn translator's notes (EPUB footnotes) on or off for the series; lines translated
        from now on change, earlier ones keep theirs. 409 if the bible changed since
        ``revision``."""
        return _store_call(
            lambda: services.set_translator_notes(
                settings, vid, body.enabled, revision=body.revision
            )
        )

    @r.post("/volumes/{vid}/bible/approve")
    def bible_approve(vid: int) -> services.BibleView:
        """Mark the bible reviewed (also confirms this volume's proposed edges)."""

        def approve() -> services.BibleView:
            services.approve_bible(settings, vid)
            return services.bible_view(settings, vid)

        return _store_call(approve)

    @r.post("/volumes/{vid}/bible/pending/dismiss")
    def bible_pending_dismiss(vid: int, body: PendingDismissBody) -> services.BibleView:
        """Stop offering to retranslate these changed characters' scenes (until they change
        again); a finished ``bible-retranslate`` job does the same by itself."""
        return _store_call(lambda: services.dismiss_bible_changes(settings, vid, body.characters))

    @r.get("/volumes/{vid}/bible/usage")
    def bible_usage(vid: int) -> services.NotebookUsage:
        """How many of this volume's lines mention each notebook entry, and nested names."""
        return _store_call(lambda: services.notebook_usage(settings, vid))

    @r.get("/volumes/{vid}/bible/usage/lines")
    def bible_usage_lines(
        vid: int,
        kind: Literal["character", "term"],
        key: str,
        limit: Annotated[int, Query(ge=1, le=1000)] = 200,
    ) -> list[services.EntryLine]:
        """The lines mentioning one entry (``key`` = character id or glossary source)."""
        return _store_call(lambda: services.notebook_lines(settings, vid, kind, key, limit=limit))

    @r.get("/style-presets")
    def style_presets_list() -> list[services.StylePresetView]:
        """Style-note templates: built-in genres, then the user's own."""
        return services.list_style_presets(settings)

    @r.put("/style-presets/{name}")
    def style_preset_put(name: str, body: StylePresetBody) -> services.StylePresetView:
        """Save (or overwrite) one of the user's presets; built-in names are refused (422)."""
        return _edit_call(lambda: services.save_style_preset(settings, name, body.text))

    @r.delete("/style-presets/{name}", status_code=204)
    def style_preset_delete(name: str) -> None:
        _edit_call(lambda: services.delete_style_preset(settings, name))

    @r.post("/volumes/{vid}/style-presets/{name}/apply")
    def style_preset_apply(vid: int, name: str, body: PresetApplyBody) -> services.BibleSaved:
        """Fill the series' style notes from a preset; 409 if the bible changed since."""
        return _edit_call(  # BibleConflictError is a StoreError: 409
            lambda: services.apply_style_preset(
                settings, vid, name, revision=body.revision, mode=body.mode
            )
        )

    @r.post("/probe")
    def probe(body: ProbeBody) -> services.ProbeView:
        """One real, paid call (≤ 0.05 USD) translating a fixed line with ``model`` (default:
        the translate model): format, latency, tokens and cost. The UI asks before calling."""
        return _edit_call(lambda: services.probe_model(settings, body.model))

    @r.get("/termsets")
    def termsets_list() -> list[services.TermsetView]:
        """Shared CSV term sets in ``<data>/termsets/`` (``entries`` -1 = unreadable file)."""
        return services.list_termsets(settings)

    @r.post("/volumes/{vid}/termsets/{name}/import")
    def termset_import(vid: int, name: str) -> services.TermsetImported:
        """Add the set's entries this series lacks; entries already in the notebook are kept."""
        return _edit_call(lambda: services.import_termset(settings, vid, name))

    @r.post("/volumes/{vid}/termsets/{name}/export", status_code=201)
    def termset_export(vid: int, name: str, overwrite: bool = False) -> services.TermsetView:
        """Save the series glossary as a shared set; 409 if the name exists and not overwrite."""
        try:
            return _edit_call(
                lambda: services.export_termset(settings, vid, name, overwrite=overwrite)
            )
        except FileExistsError as err:
            raise _http(409, err) from None

    @r.get("/volumes/{vid}/segments")
    def segments(
        vid: int,
        chapter: int | None = None,
        issue: str | None = None,
        status: services.LineStatus | None = None,
    ) -> list[services.SegmentView]:
        """Lines of a volume or chapter; ``issue`` = open QA code, ``status`` = translation."""
        return _store_call(
            lambda: services.list_segment_views(
                settings, vid, chapter_id=chapter, issue_code=issue, status=status
            )
        )

    @r.post("/volumes/{vid}/replace/preview")
    def replace_preview(vid: int, body: services.ReplaceQuery) -> services.ReplacePreview:
        """Find literal text in the translations (volume or series) and show the result."""
        return _store_call(lambda: services.find_replace(settings, vid, body))

    @r.post("/volumes/{vid}/replace/apply")
    def replace_apply(vid: int, body: ReplaceBody) -> services.ReplaceApplied:
        """Replace in the picked lines (locked as hand edits only with ``lock``); targets are
        recomputed from the query, the ids only narrow them. 409 while a run holds any touched
        volume (its lock)."""
        return _store_call(
            lambda: services.apply_replace(
                settings, vid, body.query, body.segment_ids, lock=body.lock
            )
        )

    @r.put("/segments/{sid}")
    def segment_put(sid: int, body: SegmentBody) -> services.SegmentView:
        """A hand edit: locked (``human_locked``) so no machine run overwrites it."""
        return _edit_call(lambda: services.edit_segment(settings, sid, body.text))

    @r.put("/segments/{sid}/note")
    def segment_note_put(sid: int, body: NoteBody) -> services.SegmentView:
        """Write or change a line's translator's note by hand (the line is not locked); an
        empty text removes it. 422 for a line not translated yet or a note too long."""
        return _edit_call(lambda: services.set_translator_note(settings, sid, body.text))

    @r.delete("/segments/{sid}/note")
    def segment_note_delete(sid: int) -> services.SegmentView:
        return _edit_call(lambda: services.set_translator_note(settings, sid, None))

    @r.post("/segments/{sid}/unlock")
    def segment_unlock(sid: int) -> services.SegmentView:
        return _store_call(lambda: services.unlock_segment(settings, sid))

    @r.get("/segments/{sid}/attempts")
    def segment_attempts(sid: int) -> list[repo.AttemptRow]:
        return _store_call(lambda: services.segment_attempts(settings, sid))

    @r.post("/segments/{sid}/attempts/{aid}/restore")
    def segment_restore(sid: int, aid: int) -> services.SegmentView:
        return _edit_call(lambda: services.restore_attempt(settings, sid, aid))

    @r.get("/volumes/{vid}/issues")
    def issues(vid: int, include_resolved: bool = False) -> list[repo.QaIssueRow]:
        return _store_call(
            lambda: services.list_issues(settings, vid, include_resolved=include_resolved)
        )

    @r.get("/volumes/{vid}/issues/page")
    def issue_page(
        vid: int,
        code: str | None = None,
        group: services.IssueGroup | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=2000)] = 50,
    ) -> services.IssuePage:
        """One page of the open issues (by code or group) with their lines and the counts of
        all of them: the inbox and the finished volume page load this, not every line."""
        return _store_call(
            lambda: services.issue_page(
                settings, vid, code=code, group=group, offset=offset, limit=limit
            )
        )

    @r.post("/volumes/{vid}/qa")
    def qa_run(vid: int) -> list[repo.QaIssueRow]:
        """Rerun the offline checks (no LLM call) and return the open issues."""
        return _store_call(lambda: services.rerun_qa(settings, vid))

    @r.post("/issues/{iid}/resolve")
    def issue_resolve(iid: int) -> repo.QaIssueRow:
        return _store_call(lambda: services.resolve_issue(settings, iid))

    @r.post("/volumes/{vid}/keep")
    def keep_phrase(vid: int, body: KeepBody) -> services.KeptPhrase:
        """Always keep a phrase as is (notebook entry); returns the open issues re-checked."""
        return _route_call(lambda: services.keep_phrase(settings, vid, body.phrase))

    @r.get("/volumes/{vid}/qa-rules")
    def qa_rules(vid: int) -> list[services.QaRule]:
        """Style checks of the volume's series and whether each is on."""
        return _store_call(lambda: services.qa_rules(settings, vid))

    @r.put("/volumes/{vid}/qa-rules/{code}")
    def set_qa_rule(vid: int, code: str, body: QaRuleBody) -> list[services.QaRule]:
        """Switch a style check on/off for the whole series; the volume is re-checked."""
        return _route_call(lambda: services.set_qa_rule(settings, vid, code, body.on))

    @r.get("/volumes/{vid}/rules")
    def rules_list(vid: int) -> services.RulesView:
        """Post-translation replacement rules: global first, then this volume's series."""
        return _store_call(lambda: services.list_rules(settings, vid))

    @r.post("/volumes/{vid}/rules", status_code=201)
    def rule_add(
        vid: int, body: services.RuleInput, scope: Literal["global", "series"] = "series"
    ) -> repo.RuleRow:
        """Append a rule (``scope=global`` applies to every series); 422 for a broken regex."""
        return _edit_call(lambda: services.add_rule(settings, vid, body, scope=scope))

    @r.put("/rules/{rule_id}")
    def rule_put(
        rule_id: int, body: services.RuleInput, ordinal: int | None = None
    ) -> repo.RuleRow:
        return _edit_call(lambda: services.edit_rule(settings, rule_id, body, ordinal=ordinal))

    @r.delete("/rules/{rule_id}", status_code=204)
    def rule_delete(rule_id: int) -> Response:
        _store_call(lambda: services.delete_rule(settings, rule_id))
        return Response(status_code=204)

    @r.post("/volumes/{vid}/rules/apply")
    def rules_apply(vid: int, write: bool = False) -> services.RulesApplied:
        """Preview (default) or apply the rules to existing machine text; hand edits are never
        touched. 409 while a job of this volume runs."""
        if write and manager.running(vid):
            raise _job_running()
        return _store_call(lambda: services.apply_rules(settings, vid, write=write))

    @r.get("/volumes/{vid}/rule-suggestions")
    def rule_suggestions(
        vid: int,
        min_count: Annotated[int, Query(ge=1, le=1000)] = 2,
        limit: Annotated[int, Query(ge=1, le=200)] = services.SUGGESTION_LIMIT,
    ) -> services.SuggestionsView:
        """Changes the reader made by hand in at least ``min_count`` lines of the series, most
        frequent first: each can become a rule or (with ``source_term``) a notebook entry.
        Offline and free."""
        return _store_call(
            lambda: services.rule_suggestions(settings, vid, min_count=min_count, limit=limit)
        )

    @r.post("/volumes/{vid}/rule-suggestions/rule", status_code=201)
    def rule_suggestion_rule(vid: int, body: services.SuggestionKey) -> repo.RuleRow:
        """Add the suggestion as a series rule (machine text only; preview with ``rules/apply``).
        422 ``suggestion_gone`` when it is no longer suggested."""
        return _edit_call(lambda: services.suggestion_to_rule(settings, vid, body))

    @r.post("/volumes/{vid}/rule-suggestions/glossary", status_code=201)
    def rule_suggestion_glossary(vid: int, body: services.SuggestionKey) -> GlossaryEntry:
        """Add the suggestion to the series notebook as ``source_term`` → ``new``; 422
        ``suggestion_no_term`` when no English term clearly maps to it."""
        return _edit_call(lambda: services.suggestion_to_glossary(settings, vid, body))

    @r.post("/volumes/{vid}/rule-suggestions/dismiss", status_code=204)
    def rule_suggestion_dismiss(vid: int, body: services.SuggestionKey) -> Response:
        """Never suggest this change again for the series."""
        _store_call(lambda: services.dismiss_suggestion(settings, vid, body))
        return Response(status_code=204)

    @r.get("/volumes/{vid}/export")
    def export_last(vid: int) -> services.ExportView:
        return _store_call(lambda: services.last_export(settings, vid)[0])

    @r.post("/volumes/{vid}/export")
    def export_run(vid: int, body: ExportBody | None = None) -> services.ExportView:
        """Build the Vietnamese EPUB into the library's out dir (runs epubcheck if installed);
        the body is optional."""

        def run() -> services.ExportView:
            title = ((body.title if body else None) or "").strip() or None
            allow = body.allow_stale if body else False
            bilingual = body.bilingual if body else False
            style = body.style if body else None
            services.export(
                settings, vid, title=title, allow_stale=allow, bilingual=bilingual, style=style
            )
            return services.last_export(settings, vid)[0]

        return _store_call(run)

    @r.get("/fonts")
    def fonts_get() -> list[FontFamilyInfo]:
        """List built-in OFL Vietnamese fonts and user-uploaded custom fonts (ADR-0022)."""
        return _call(lambda: services.fonts_list(settings))

    @r.post("/fonts", status_code=201)
    def fonts_upload(
        file: Annotated[UploadFile, File()],
        family_id: Annotated[str, Form()] = "",
    ) -> FontFamilyInfo:
        """Upload a .ttf/.otf/.woff/.woff2 font, check Vietnamese coverage, and store it."""
        tmp = _save_upload(settings.data_dir, file, limit=MAX_FONT_BYTES, code="font_too_large")

        def _do_upload() -> FontFamilyInfo:
            try:
                return services.font_upload(
                    settings, data, name, family_id=family_id.strip() or None
                )
            except EpubError as err:
                raise _http(422, err) from None

        try:
            data = tmp.read_bytes()
            name = file.filename or "font.ttf"
            return _call(_do_upload)
        finally:
            tmp.unlink(missing_ok=True)

    @r.delete("/fonts/{font_id}", status_code=204)
    def fonts_delete(font_id: str) -> Response:
        """Delete a user-uploaded custom font family."""
        _store_call(lambda: services.font_delete(settings, font_id))
        return Response(status_code=204)

    @r.get("/settings/export-style")
    def export_style_get() -> ExportStyle:
        return services.export_style_view(settings)

    @r.put("/settings/export-style")
    def export_style_put(body: ExportStyle) -> ExportStyle:
        return _call(
            lambda: services.set_export_style(settings, body, guard=manager.budget_write())
        )

    @r.get("/settings/review")
    def review_settings_get() -> services.ReviewSettingsView:
        return services.review_settings_view(settings)

    @r.put("/settings/review")
    def review_settings_put(body: services.ReviewSettingsView) -> services.ReviewSettingsView:
        return _call(
            lambda: services.set_review_settings(settings, body, guard=manager.settings_write())
        )

    @r.get("/volumes/{vid}/review-report")
    def review_report_get(vid: int) -> ReviewReportView:
        """Latest MAS-LitEval AI quality audit report and recent auto-fix/dismiss actions."""
        return _store_call(lambda: services.last_review_report(settings, vid))

    @r.get("/volumes/{vid}/export/file", response_class=FileResponse)
    def export_file(vid: int) -> FileResponse:
        _view, path = _store_call(lambda: services.last_export(settings, vid))
        if path is None:
            raise _http(404, None, "chưa có bản xuất để tải", "no_export")
        return FileResponse(path, media_type="application/epub+zip", filename=path.name)

    @r.post("/volumes/{vid}/export/save")
    def export_save(vid: int) -> services.SavedExport:
        """Copy the latest export into the user's Downloads folder (desktop shell: WebView
        blob downloads are unreliable); never overwrites, the response says where it went."""
        return _store_call(lambda: services.save_export_copy(settings, vid))

    @r.get("/events", response_class=StreamingResponse)
    async def events(
        request: Request, limit: Annotated[int | None, Query(ge=1)] = None
    ) -> StreamingResponse:
        """Server-sent events: ``job`` = :class:`JobEvent` JSON on every change of a job;
        ``route`` = :class:`RouteEvent` when a running job switches model.

        The desktop client reads it with ``fetch`` + a stream reader, since ``EventSource``
        cannot send the Authorization header and the token must stay out of URLs. ``limit``
        ends the stream after that many events (tests, one-shot polling).
        """

        async def stream() -> AsyncIterator[str]:
            watcher = await run_in_threadpool(JobWatcher, settings.db_path)

            def poll() -> list[tuple[str, BaseModel]]:
                manager.sweep()  # a job whose window was killed must not stay "running" here
                jobs: list[tuple[str, BaseModel]] = [("job", e) for e in watcher.poll()]
                return jobs + [("route", e) for e in watcher.poll_routes()]

            sent, quiet, held = 0, 0.0, False
            try:
                yield f"retry: {SSE_RETRY_MS}\n\n"
                while True:
                    for name, ev in await run_in_threadpool(poll):
                        yield _sse(name, ev.model_dump_json())
                        sent, quiet, held = sent + 1, 0.0, True
                        if limit is not None and sent >= limit:
                            return
                    if await request.is_disconnected():
                        return
                    await asyncio.sleep(SSE_POLL_S)
                    quiet += SSE_POLL_S
                    # The heartbeat keeps idle proxies/WebViews from timing out. The one right
                    # after an event pushes it through: WebKitGTK holds the tail of a chunk until
                    # more bytes arrive, so a job's end showed up to 15 s late.
                    if held or quiet >= SSE_HEARTBEAT_S:
                        yield ": ping\n\n"
                        quiet, held = 0.0, False
            finally:
                watcher.close()

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @r.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @r.get("/connections")
    def connections() -> list[services.ConnectionView]:
        return _call(lambda: services.list_connection_views(settings))

    @r.get("/readiness")
    def readiness() -> list[services.StageReadiness]:
        """Can each paid step's model run here (key, store, binary)? No network call; the
        library shows the way to Settings while one cannot."""
        return _call(lambda: services.stage_readiness(settings))

    @r.get("/connections/{conn_id}/models")
    def connection_models(conn_id: str) -> services.ModelListView:
        """Models the endpoint serves (``GET /models``, free); failures come back as text."""
        return _call(lambda: services.list_provider_models(settings, conn_id))

    @r.get("/chatgpt/sign-in")
    def chatgpt_sign_in_get() -> services.ChatGptSignIn:
        return services.chatgpt_sign_in_state()

    @r.post("/chatgpt/sign-in")
    def chatgpt_sign_in_start() -> services.ChatGptSignIn:
        """Open the browser sign-in (experimental, ADR-0009); poll GET until it ends."""
        return _call(services.start_chatgpt_sign_in)

    @r.delete("/chatgpt/sign-in")
    def chatgpt_sign_out() -> services.ChatGptSignIn:
        return _call(services.chatgpt_sign_out)

    @r.put("/providers/{name}")
    def provider_put(name: str, body: services.ProviderBody) -> services.ConnectionView:
        """Add or edit a custom OpenAI-compatible provider (saved to app-settings.json)."""
        return _call(
            lambda: services.upsert_custom_provider(
                settings, name, body, guard=manager.settings_write()
            )
        )

    @r.delete("/providers/{name}")
    def provider_delete(name: str) -> list[services.ConnectionView]:
        """Remove a custom provider and its key; 409 while a step still uses it."""

        def run() -> list[services.ConnectionView]:
            services.delete_custom_provider(settings, name, guard=manager.settings_write())
            return services.list_connection_views(settings)

        return _call(run)

    @r.post("/open-link", status_code=204)
    def open_link(body: LinkBody) -> None:
        """Open an https link in the user's browser (the shell has no opener of its own)."""
        _opened(lambda: opener.open_link(body.url))

    @r.post("/open-downloads", status_code=204)
    def open_downloads() -> None:
        """Show the Downloads folder, where exports are saved, in the file manager."""
        _opened(lambda: opener.open_folder(services.downloads_dir()))

    @r.get("/sharing/opds")
    def sharing_get() -> SharingView:
        """Whether exported books are shared over OPDS on the home network (ADR-0016)."""
        return share.status()

    @r.post("/sharing/opds")
    def sharing_start() -> SharingView:
        """Start sharing ``out/`` read-only on the LAN with a fresh PIN; a running share is
        returned unchanged. 409 ``opds_port_busy`` when the port is taken."""
        try:
            return share.start()
        except SharingError as err:
            found = code_of(err)
            status = 409 if found and found[0] == "opds_port_busy" else 503
            raise _http(status, err) from None

    @r.delete("/sharing/opds")
    def sharing_stop() -> SharingView:
        return share.stop()

    @r.get("/folders")
    def folders() -> services.FoldersView:
        return services.folders(settings)

    @r.post("/open-data-folder", status_code=204)
    def open_data_folder() -> None:
        """Show the library's data folder (books, database, logs) in the file manager."""
        _opened(lambda: opener.open_folder(settings.data_dir.resolve()))

    @r.get("/settings/budget")
    def budget_get() -> services.BudgetNow | None:
        return _call(lambda: services.budget_view(settings))

    @r.put("/settings/budget")
    def budget_put(body: services.BudgetView) -> services.BudgetView:
        return _call(lambda: services.set_budget(settings, body, guard=manager.budget_write()))

    @r.get("/settings/thinking")
    def thinking_get() -> services.ThinkingView:
        return _call(lambda: services.thinking_view(settings))

    @r.put("/settings/thinking")
    def thinking_put(body: services.ThinkingView) -> services.ThinkingView:
        return _call(lambda: services.set_thinking(settings, body, guard=manager.settings_write()))

    @r.get("/stage-models")
    def stage_models_get() -> services.StageModels:
        return _call(lambda: services.stage_models(settings))

    @r.put("/stage-models")
    def stage_models_put(body: services.StageModels) -> services.StageModels:
        return _call(
            lambda: services.set_stage_models(settings, body, guard=manager.settings_write())
        )

    @r.get("/connections/{conn_id}/secret")
    def secret_get(conn_id: str) -> services.SecretInfo:
        return _call(lambda: services.connection_secret(settings, conn_id))

    @r.put("/connections/{conn_id}/secret")
    def secret_put(conn_id: str, body: SecretBody) -> services.SecretInfo:
        return _call(lambda: services.set_connection_secret(settings, conn_id, body.value))

    @r.delete("/connections/{conn_id}/secret")
    def secret_delete(conn_id: str) -> services.SecretInfo:
        return _call(lambda: services.delete_connection_secret(settings, conn_id))

    @r.get("/secrets")
    def secrets_status() -> services.SecretBackendView:
        return _call(services.secret_backend_view)

    @r.post("/secrets/setup")
    def secrets_setup(body: SetupBody) -> services.SecretBackendView:
        return _call(lambda: services.setup_secret_backend(body.backend, body.password))

    @r.post("/secrets/unlock")
    def secrets_unlock(body: PasswordBody) -> services.SecretBackendView:
        return _call(lambda: services.unlock_vault(body.password))

    @r.post("/secrets/lock")
    def secrets_lock() -> services.SecretBackendView:
        return _call(services.lock_vault)

    return r


async def _http_error(request: Request, exc: Exception) -> Response:
    """FastAPI's body plus the error's stable ``code`` and ``params`` when it has them."""
    assert isinstance(exc, StarletteHTTPException)
    found = code_of(exc)
    if found is None:
        return await http_exception_handler(request, exc)
    code, params = found
    body = {"detail": exc.detail, "code": code, "params": params}
    return JSONResponse(body, status_code=exc.status_code, headers=exc.headers)


async def _validation_error(request: Request, exc: Exception) -> Response:
    """FastAPI's default 422 echoes the rejected ``input`` (a key sent as text/plain, or under
    a wrong field name); under /api/v1 only where and why is returned."""
    assert isinstance(exc, RequestValidationError)
    if not request.url.path.startswith("/api/v1/"):
        return await request_validation_exception_handler(request, exc)
    detail = [
        {"loc": e.get("loc"), "type": e.get("type"), "msg": e.get("msg")} for e in exc.errors()
    ]
    # The app says this in its own language (ADR-0011); "detail" keeps its list for old clients.
    names = [str(n) for e in exc.errors() for n in e.get("loc", ())[-1:] if isinstance(n, str)]
    fields = ", ".join(dict.fromkeys(names)) or "body"
    body = {"detail": detail, "code": "invalid_request", "params": {"fields": fields}}
    return JSONResponse(body, status_code=422)


UPLOAD_PATHS = frozenset({"/api/v1/volumes/import", "/api/v1/fonts"})
# Uploads under a volume id: a reference translation (ADR-0017).
_UPLOAD_PATTERN = re.compile(r"/api/v1/volumes/\d+/reference")
MAX_JSON_BODY = 8 << 20  # bytes


def _is_upload(path: str) -> bool:
    return path in UPLOAD_PATHS or _UPLOAD_PATTERN.fullmatch(path) is not None


async def _buffered(receive: Receive, limit: int) -> tuple[int, Receive, bool]:
    """Read a whole request body of unknown length, up to ``limit`` bytes. Returns how much
    was read, a receive that replays it, and whether it went past the limit."""
    chunks: list[bytes] = []
    size = 0
    while True:
        message = await receive()
        if message["type"] != "http.request":
            break  # the client went away: let the app see it
        chunks.append(message.get("body", b""))
        size += len(chunks[-1])
        if size > limit:
            return size, receive, True
        if not message.get("more_body", False):
            break
    replayed = False

    async def replay() -> Message:
        nonlocal replayed
        if replayed:
            return await receive()
        replayed = True
        return {"type": "http.request", "body": b"".join(chunks), "more_body": False}

    return size, replay, False


class UploadLimit:
    """Refuse an upload by its Content-Length before the body is read.

    Starlette spools a multipart file part to a temp file in full before the route runs, so a
    check in the route comes after the disk filled. No length (chunked) is refused too: the
    WebView's ``fetch(FormData)`` always sends one. Plain ASGI so it covers both apps.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] in {"POST", "PUT", "PATCH"}
            and not (scope["method"] == "POST" and _is_upload(scope["path"]))
        ):
            # JSON bodies (a whole notebook is a few hundred KB): refuse a huge one by its
            # length instead of parsing it in memory.
            length = Headers(scope=scope).get("content-length", "")
            too_large = length.isdigit() and int(length) > MAX_JSON_BODY
            if not length.isdigit():
                # No length (chunked): read it here, counting, and hand the app what was read.
                _, receive, too_large = await _buffered(receive, MAX_JSON_BODY)
            if too_large:
                mb = MAX_JSON_BODY >> 20
                body = {
                    "detail": f"dữ liệu gửi lên quá lớn (giới hạn {mb} MB)",
                    "code": "body_too_large",
                    "params": {"mb": mb},
                }
                await JSONResponse(body, status_code=413)(scope, receive, send)
                return
        if scope["type"] == "http" and scope["method"] == "POST" and _is_upload(scope["path"]):
            is_ref = _UPLOAD_PATTERN.fullmatch(scope["path"]) is not None
            is_font = scope["path"] == "/api/v1/fonts"
            cap = MAX_REFERENCE_BYTES if is_ref else MAX_FONT_BYTES if is_font else MAX_UPLOAD
            err_code = (
                "reference_too_large"
                if is_ref
                else "font_too_large"
                if is_font
                else "file_too_large"
            )
            length = Headers(scope=scope).get("content-length", "")
            if not length.isdigit() or int(length) > cap + (64 << 10):  # + form fields
                mb = cap >> 20
                body = {
                    "detail": f"tệp quá lớn (giới hạn {mb} MB)",
                    "code": err_code,
                    "params": {"mb": mb},
                }
                deny = JSONResponse(body, status_code=413)
                await deny(scope, receive, send)
                return
        await self.app(scope, receive, send)


def install(app: FastAPI, settings: Settings, manager: JobManager) -> None:
    """Mount the v1 routes and their error handling on ``serve`` or the sidecar."""
    # Kept on the app so `serve` stops sharing when it shuts down.
    app.state.opds_share = OpdsShare(settings.out_dir, settings.opds_port)
    app.include_router(router(settings, manager, app.state.opds_share))
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(StarletteHTTPException, _http_error)
    app.add_middleware(UploadLimit)
