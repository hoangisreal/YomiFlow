"""The translated lines: read, find and replace, hand edits, earlier attempts."""

from fastapi import APIRouter
from pydantic import BaseModel

from yomiflow.infra.store import repo
from yomiflow.interfaces.web.errors import edit_call, store_call
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class ReplaceBody(BaseModel):
    query: services.ReplaceQuery
    segment_ids: list[int]  # lines picked from the preview
    lock: bool = False  # write them as locked hand edits (default: they stay as they were)
    # What the preview showed for each picked line; one changed since is skipped.
    before: dict[int, str] | None = None


class SegmentBody(BaseModel):
    text: str
    seen: str | None = None  # the stored text on the reader's screen; 409 when it is another by now


class RestoreBody(BaseModel):
    seen: str | None = None  # as in SegmentBody


class NoteBody(BaseModel):
    text: str  # the translator's note; empty removes it


def add_routes(r: APIRouter, settings: Settings) -> None:
    @r.get("/volumes/{vid}/segments")
    def segments(
        vid: int,
        chapter: int | None = None,
        q: str | None = None,
        issue: str | None = None,
        status: services.LineStatus | None = None,
    ) -> list[services.SegmentView]:
        """Lines of a volume or chapter; ``issue`` = open QA code, ``status`` = translation."""
        return store_call(
            lambda: services.list_segment_views(
                settings, vid, chapter_id=chapter, issue_code=issue, status=status, query=q
            )
        )

    @r.post("/volumes/{vid}/replace/preview")
    def replace_preview(vid: int, body: services.ReplaceQuery) -> services.ReplacePreview:
        """Find literal text in the translations (volume or series) and show the result."""
        return store_call(lambda: services.find_replace(settings, vid, body))

    @r.post("/volumes/{vid}/replace/apply")
    def replace_apply(vid: int, body: ReplaceBody) -> services.ReplaceApplied:
        """Replace in the picked lines (locked as hand edits only with ``lock``); targets are
        recomputed from the query, the ids only narrow them. 409 while a run holds any touched
        volume (its lock)."""
        return store_call(
            lambda: services.apply_replace(
                settings, vid, body.query, body.segment_ids, lock=body.lock, before=body.before
            )
        )

    @r.put("/segments/{sid}")
    def segment_put(sid: int, body: SegmentBody) -> services.SegmentView:
        """A hand edit: locked (``human_locked``) so no machine run overwrites it."""
        return edit_call(lambda: services.edit_segment(settings, sid, body.text, seen=body.seen))

    @r.put("/segments/{sid}/note")
    def segment_note_put(sid: int, body: NoteBody) -> services.SegmentView:
        """Write or change a line's translator's note by hand (the line is not locked); an
        empty text removes it. 422 for a line not translated yet or a note too long."""
        return edit_call(lambda: services.set_translator_note(settings, sid, body.text))

    @r.delete("/segments/{sid}/note")
    def segment_note_delete(sid: int) -> services.SegmentView:
        return edit_call(lambda: services.set_translator_note(settings, sid, None))

    @r.post("/segments/{sid}/unlock")
    def segment_unlock(sid: int) -> services.SegmentView:
        return store_call(lambda: services.unlock_segment(settings, sid))

    @r.get("/segments/{sid}/attempts")
    def segment_attempts(sid: int) -> list[repo.AttemptRow]:
        return store_call(lambda: services.segment_attempts(settings, sid))

    @r.post("/segments/{sid}/attempts/{aid}/restore")
    def segment_restore(
        sid: int, aid: int, body: RestoreBody | None = None
    ) -> services.SegmentView:
        seen = body.seen if body is not None else None
        return edit_call(lambda: services.restore_attempt(settings, sid, aid, seen=seen))
