"""Import in two steps: a file waits with a guess of where it belongs, then it is imported."""

import sqlite3
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field

from yomiflow.content.epub.cover import COVER_TYPES
from yomiflow.content.epub.errors import EpubError
from yomiflow.content.formats.errors import FormatError
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces.web.errors import http_error, store_call
from yomiflow.interfaces.web.uploads import save_upload
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.importing import MAX_VOLUME


class ImportAs(BaseModel):
    """Where the reader put it. A blank series is guessed; no volume: the next free one."""

    series: str = Field(default="", max_length=300)
    volume: int | None = Field(default=None, ge=1, le=MAX_VOLUME)
    title: str | None = Field(default=None, max_length=500)
    encoding: str | None = Field(default=None, max_length=40)
    source_lang: Literal["auto", "en", "ja"] = "auto"


def import_call[T](fn: Callable[[], T]) -> T:
    """Refusals of a book as HTTP errors: 409 for a place that is taken, 422 for the file."""
    try:
        return fn()
    except (EpubError, FormatError) as err:
        raise http_error(422, err) from None
    except StoreError as err:
        raise http_error(409, err) from None
    except sqlite3.IntegrityError:
        # Another import took the same series or volume number between the checks and
        # the write; SQLite's own text ("UNIQUE constraint failed: …") means nothing here.
        detail = "sách hoặc số tập này vừa được nhập ở nơi khác; tải lại thư viện rồi thử lại"
        raise http_error(409, None, detail, "import_conflict") from None


def add_routes(r: APIRouter, settings: Settings) -> None:
    @r.post("/imports", status_code=201)
    def import_stage(file: Annotated[UploadFile, File()]) -> services.Incoming:
        """Keep a book until it is imported (24 hours at most) and say what it seems to be:
        title, series, number, and whether this very file is on the shelf. 422 not a usable
        book, 413 too large."""
        tmp = save_upload(settings.data_dir, file)
        try:
            return import_call(lambda: services.stage_book(settings, tmp, file.filename or "book"))
        finally:
            tmp.unlink(missing_ok=True)

    @r.post("/imports/sample")
    def import_sample() -> services.Imported:
        """Put YomiFlow's own short English story on the shelf, to look around with. Not translated,
        and no model is called. Asked again, it answers with the copy that is there."""
        return import_call(lambda: services.import_sample(settings))

    @r.get(
        "/imports/{incoming_id}/cover",
        response_class=Response,
        responses={200: {"content": {t: {} for t in sorted(set(COVER_TYPES.values()))}}},
    )
    def import_cover(incoming_id: str) -> Response:
        """The cover of a waiting book; 404 when it has none."""
        found = store_call(lambda: services.incoming_cover(settings, incoming_id))
        if found is None:
            raise HTTPException(404, "cover")
        return Response(found[0], media_type=found[1], headers={"Cache-Control": "no-store"})

    @r.post("/imports/{incoming_id}/commit", status_code=201)
    def import_commit(incoming_id: str, body: ImportAs) -> services.Imported:
        """Import a waiting book. After a refusal it keeps waiting, to be corrected."""
        return import_call(
            lambda: services.import_incoming(
                settings,
                incoming_id,
                series=body.series.strip(),
                volume=body.volume,
                title=(body.title or "").strip() or None,
                encoding=(body.encoding or "").strip() or None,
                source_lang=None if body.source_lang == "auto" else body.source_lang,
            )
        )

    @r.delete("/imports/{incoming_id}", status_code=204)
    def import_drop(incoming_id: str) -> None:
        """Forget a waiting book."""
        services.drop_incoming(settings, incoming_id)
