"""Rearranging the shelf (volumes between series, their numbers, series names and order), and
taking books back to untranslated."""

from fastapi import APIRouter
from pydantic import BaseModel, Field

from yomiflow.infra.store import repo
from yomiflow.interfaces.web.errors import store_call
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class SeriesName(BaseModel):
    name: str = Field(max_length=300)


class MergeInto(BaseModel):
    into: int


class SeriesOrder(BaseModel):
    series_ids: list[int] = Field(max_length=5000)


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    def arrange(change: services.Arrangement) -> services.Arranged:
        with manager.idle_volumes(services.affected_volumes(settings, change)):
            return services.arrange_volumes(settings, change)

    @r.post("/volumes/arrange")
    def volumes_arrange(body: services.Arrangement) -> services.Arranged:
        """Move volumes to a series (or a ``new_series``), renumber or retitle them: all or
        none. ``before`` of the answer, sent back, undoes it. 409 (coded) for a number already
        taken, a book the series already has, or a volume of these series at work."""
        return store_call(lambda: arrange(body))

    @r.post("/reset/preview")
    def reset_preview(body: services.ResetAsk) -> services.ResetPreview:
        """What a reset would take away: machine lines, hand edits, notebook entries."""
        return store_call(lambda: services.reset_preview(settings, body))

    @r.post("/reset")
    def reset(body: services.ResetAsk) -> services.ResetDone:
        """Take volumes, chapters or the notebooks of their series back to how they were after
        the import; calls no model. Hand edits go only with ``hand_edits``. 409 while a volume
        it touches is at work, or with more hand edits than ``hand_edits_seen``."""

        def run() -> services.ResetDone:
            with manager.idle_volumes(services.reset_volumes(settings, body)):
                return services.reset(settings, body)

        return store_call(run)

    @r.patch("/series/{series_id}")
    def series_rename(series_id: int, body: SeriesName) -> repo.SeriesRow:
        """Rename a series; 409 ``series_name_taken`` when another one on the shelf has it."""
        return store_call(lambda: services.rename_series(settings, series_id, body.name))

    @r.post("/series/{series_id}/merge")
    def series_merge(series_id: int, body: MergeInto) -> services.Arranged:
        """Move every volume of a series into another one, which keeps its notebook."""
        return store_call(lambda: arrange(services.merge_plan(settings, series_id, body.into)))

    @r.put("/series/order", status_code=204)
    def series_order(body: SeriesOrder) -> None:
        """The order of the series on the shelf; those left out come after."""
        store_call(lambda: services.order_series(settings, body.series_ids))
