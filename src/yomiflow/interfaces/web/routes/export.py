"""The Vietnamese EPUB: export, fonts, typography, the AI review report."""

from typing import Annotated

from fastapi import APIRouter, File, Form, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from yomiflow.content.epub.errors import EpubError
from yomiflow.content.epub.style import MAX_FONT_BYTES, ExportStyle, FontFamilyInfo
from yomiflow.engines.translate.audit import ReviewReportView
from yomiflow.engines.translate.reading import Kind
from yomiflow.interfaces.web.errors import call, edit_call, http_error, store_call
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.uploads import save_upload
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class ExportBody(BaseModel):
    title: str | None = None  # Vietnamese title written into the book's metadata
    # Stale segments (old text after a failed re-translation) refuse the export (409) unless
    # the user confirmed shipping them.
    allow_stale: bool = False
    # Keep each English body paragraph above its Vietnamese translation (separate file name).
    bilingual: bool = False
    # Optional font & typography choices (ADR-0022); None uses settings.export_style.
    style: ExportStyle | None = None
    captions: dict[str, Annotated[str, Field(min_length=1, max_length=1200)]] | None = None


class SuggestionBody(BaseModel):
    """Which finding of the shown report; its text is read from the stored one."""

    segment_id: int
    kind: Kind
    line_hash: str


class ApplyBody(SuggestionBody):
    suggestion: str | None = None  # the text on the reader's screen; 409 when it is another by now


class ApplyAllBody(BaseModel):
    kinds: list[Kind] = Field(min_length=1)  # which findings; the lines are worked out here
    ran_at: str  # of the report the reader is looking at


class UndoBody(BaseModel):
    batch_id: str


class DismissBody(SuggestionBody):
    dismissed: bool = True  # False brings the finding back


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    @r.get("/volumes/{vid}/illustrations")
    def images(vid: int) -> list[str]:
        return store_call(lambda: services.illustration_ids(settings, vid))

    @r.get("/volumes/{vid}/illustrations/{image_id}", response_class=Response)
    def image(vid: int, image_id: str) -> Response:
        kind, data = store_call(lambda: services.illustration(settings, vid, image_id))
        return Response(data, media_type=kind, headers={"X-Content-Type-Options": "nosniff"})

    @r.get("/volumes/{vid}/export")
    def export_last(vid: int) -> services.ExportView:
        return store_call(lambda: services.last_export(settings, vid)[0])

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
                settings,
                vid,
                title=title,
                allow_stale=allow,
                bilingual=bilingual,
                style=style,
                captions=body.captions if body else None,
            )
            return services.last_export(settings, vid)[0]

        return store_call(run)

    @r.get("/fonts")
    def fonts_get() -> list[FontFamilyInfo]:
        """List built-in OFL Vietnamese fonts and user-uploaded custom fonts (ADR-0022)."""
        return call(lambda: services.fonts_list(settings))

    @r.post("/fonts", status_code=201)
    def fonts_upload(
        file: Annotated[UploadFile, File()],
        family_id: Annotated[str, Form()] = "",
    ) -> FontFamilyInfo:
        """Upload a .ttf/.otf/.woff/.woff2 font, check Vietnamese coverage, and store it."""
        tmp = save_upload(settings.data_dir, file, limit=MAX_FONT_BYTES, code="font_too_large")

        def _do_upload() -> FontFamilyInfo:
            try:
                return services.font_upload(
                    settings, data, name, family_id=family_id.strip() or None
                )
            except EpubError as err:
                raise http_error(422, err) from None

        try:
            data = tmp.read_bytes()
            name = file.filename or "font.ttf"
            return call(_do_upload)
        finally:
            tmp.unlink(missing_ok=True)

    @r.delete("/fonts/{font_id}", status_code=204)
    def fonts_delete(font_id: str) -> Response:
        """Delete a user-uploaded custom font family."""
        store_call(lambda: services.font_delete(settings, font_id))
        return Response(status_code=204)

    @r.get("/settings/export-style")
    def export_style_get() -> ExportStyle:
        return services.export_style_view(settings)

    @r.put("/settings/export-style")
    def export_style_put(body: ExportStyle) -> ExportStyle:
        return call(lambda: services.set_export_style(settings, body, guard=manager.budget_write()))

    @r.get("/settings/review")
    def review_settings_get() -> services.ReviewSettingsView:
        return services.review_settings_view(settings)

    @r.put("/settings/review")
    def review_settings_put(body: services.ReviewSettingsView) -> services.ReviewSettingsView:
        return call(
            lambda: services.set_review_settings(settings, body, guard=manager.settings_write())
        )

    @r.get("/volumes/{vid}/review-report")
    def review_report_get(vid: int) -> ReviewReportView:
        """Latest MAS-LitEval AI quality audit report and recent auto-fix/dismiss actions."""
        return store_call(lambda: services.last_review_report(settings, vid))

    @r.post("/volumes/{vid}/review-report/apply")
    def review_suggestion_apply(vid: int, body: ApplyBody) -> services.SegmentView:
        """Write the suggested line of one finding as a hand edit (locked). 409 when the line or
        the suggestion changed since it was read, 422 when the suggestion breaks the line's tags."""
        return edit_call(
            lambda: services.apply_suggestion(
                settings,
                vid,
                body.segment_id,
                body.kind,
                body.line_hash,
                suggestion=body.suggestion,
            )
        )

    @r.post("/volumes/{vid}/review-report/apply-all")
    def review_apply_all(vid: int, body: ApplyAllBody) -> services.BulkApplied:
        """Take every suggested line of the asked kinds as hand edits; a line with two different
        suggestions is left. 409 when another review replaced the report."""
        return edit_call(lambda: services.apply_suggestions(settings, vid, body.kinds, body.ran_at))

    @r.post("/volumes/{vid}/review-report/undo")
    def review_apply_all_undo(vid: int, body: UndoBody) -> services.BulkUndone:
        """Give back the lines the newest "apply all" replaced, except those edited since."""
        return edit_call(lambda: services.undo_suggestions(settings, vid, body.batch_id))

    @r.post("/volumes/{vid}/review-report/dismiss", status_code=204)
    def review_finding_dismiss(vid: int, body: DismissBody) -> None:
        """Leave a false alarm out of the report, or bring it back."""
        edit_call(
            lambda: services.dismiss_finding(
                settings,
                vid,
                body.segment_id,
                body.kind,
                body.line_hash,
                dismissed=body.dismissed,
            )
        )

    @r.get("/volumes/{vid}/export/file", response_class=FileResponse)
    def export_file(vid: int) -> FileResponse:
        _view, path = store_call(lambda: services.last_export(settings, vid))
        if path is None:
            raise http_error(404, None, "chưa có bản xuất để tải", "no_export")
        return FileResponse(path, media_type="application/epub+zip", filename=path.name)

    @r.post("/volumes/{vid}/export/save")
    def export_save(vid: int) -> services.SavedExport:
        """Copy the latest export into the user's Downloads folder (desktop shell: WebView
        blob downloads are unreliable); never overwrites, the response says where it went."""
        return store_call(lambda: services.save_export_copy(settings, vid))
