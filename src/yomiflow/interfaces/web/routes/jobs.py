"""Runs of a volume or a series: start, stop, compare models, model per volume."""

from typing import Annotated

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.errors import edit_call, route_call, store_call
from yomiflow.interfaces.web.jobs.kinds import CompareSpec, JobKind, LineSelection, start_checked
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.jobs.series import start_series_queue
from yomiflow.usecases import comparing, planning, services
from yomiflow.usecases.config import Settings


class JobBody(BaseModel):
    kind: JobKind
    scene_id: int | None = None  # kind == "scene"
    characters: list[str] = []  # kind == "bible-retranslate": character ids whose entry changed
    # kind == "segments": the lines to translate again — picked ids and/or every line with an
    # open QA issue of this code; ``note`` tells the model why (default: the QA findings).
    segment_ids: Annotated[list[int], Field(max_length=services.MAX_REDO_LINES)] = []
    issue: str | None = None
    preview: bool = False
    note: Annotated[str, Field(max_length=500)] = ""
    # kind == "pipeline": stop after reading ahead so the reader checks the characters first;
    # kind == "auto" ignores it: the automatic mode approves the notebook itself (ADR-0025)
    review_characters: bool = False
    # kind == "pipeline" or "auto": translate the whole volume again, hand edits aside, with the
    # notebook as it is ("keep") or read ahead again ("reread").
    start_over: services.StartOver | None = None
    # kind == "caption": opaque illustration ID, never a path.
    # kind == "notebook-suggest": what the notebook should say, in the reader's own words.
    request: Annotated[str, Field(max_length=services.MAX_REQUEST)] = ""
    # And the model the reader agreed to pay for; 409 when the settings name another by now.
    model: Annotated[str, Field(max_length=300)] | None = None


class QueueBody(BaseModel):
    # What the whole series may have cost, every run included (None: only the volume cap).
    # Pipeline mode has no auto-approve: the stop for notebook review is the point (ADR-0021).
    budget_usd: Annotated[float | None, Field(gt=0, le=100_000)] = None
    # "auto": the full automatic pipeline per volume, notebook approved (ADR-0025).
    mode: planning.RunMode = "pipeline"
    # The reader was told that only EPUBs are left to write and nothing is charged; 409 when a
    # volume needs a model by now.
    export_only: bool = False
    # The volumes the cost question was about; 409 when another one would run by now.
    volume_ids: list[int] | None = None


class JobStarted(BaseModel):
    job_id: int
    already_running: bool  # one job per volume: the running one is returned instead


class JobLogPage(BaseModel):
    entries: list[repo.JobLogRow]  # oldest first
    has_more: bool  # older lines exist before the first entry


class RouteBody(BaseModel):
    models: list[str]  # "provider:model", first = primary, then the fallback chain in order


RouteSpec = Annotated[str, Field(max_length=300)]  # "provider:model"


class CompareBody(BaseModel):
    routes: Annotated[list[RouteSpec], Field(max_length=20)]  # two to six
    # Reasoning effort of each route, in their order; None or left out: as it would translate.
    efforts: Annotated[list[Thinking | None], Field(max_length=20)] = []
    # This comparison's own cap in USD, on top of the volume's (the confirm dialog's figure).
    budget_usd: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)] | None = None


class PickBody(BaseModel):
    # The comparison shown on the page (a newer one may have started since); bounded so an id
    # SQLite cannot hold is a 422, not a 500.
    run_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    choice: services.CompareChoice
    # The side liked best per passage (segment id → side), for the count on the summary.
    line_picks: Annotated[dict[int, services.CompareLabel], Field(max_length=5000)] = {}


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    @r.post("/volumes/{vid}/jobs")
    def job_start(vid: int, body: JobBody) -> JobStarted:
        """409 for an archived volume or when a model the job needs is not connected yet."""
        if body.kind == "notebook-suggest" and (agreed := body.model) is not None:
            store_call(lambda: services.require_model(settings, agreed))
        job_id, created = store_call(
            lambda: start_checked(
                manager,
                settings,
                vid,
                body.kind,
                scene_id=body.scene_id,
                chars=",".join(body.characters),
                lines=LineSelection(tuple(body.segment_ids), body.issue, body.note, body.preview),
                review_characters=body.review_characters,
                start_over=body.start_over,
                request=body.request,
                model=body.model,
            )
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/volumes/{vid}/compare/plan")
    def compare_plan(
        vid: int,
        routes: Annotated[list[RouteSpec], Query(max_length=20)],
        efforts: Annotated[list[Thinking] | None, Query(max_length=20)] = None,
    ) -> comparing.ComparePlan:
        """What comparing two to six models on the sample chapter costs (ADR-0020); 422 for a
        bad or free model, or one named twice at the same effort."""
        return edit_call(lambda: comparing.compare_plan(settings, vid, routes, efforts or ()))

    @r.post("/volumes/{vid}/compare")
    def compare_start(vid: int, body: CompareBody) -> JobStarted:
        """Start a ``compare`` job: the sample chapter by each model, stored apart from the
        volume's translations. 422 for a bad/free/repeated model, 409 when a model is not
        connected or the volume is archived."""
        spec = CompareSpec(tuple(body.routes), body.budget_usd, tuple(body.efforts))
        job_id, created = edit_call(
            lambda: start_checked(manager, settings, vid, "compare", compare=spec)
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/volumes/{vid}/compare")
    def compare_get(vid: int) -> services.CompareState:
        """The latest comparison, sides labelled A, B, C… only until a pick; plus the series' last
        verdict (which model the reader preferred)."""
        return store_call(lambda: services.compare_state(settings, vid))

    @r.post("/volumes/{vid}/compare/pick")
    def compare_pick(vid: int, body: PickBody) -> services.CompareVerdict:
        """Record the pick (an event), then reveal each side's model and cost. The first pick
        of a run stands; 404 for a run of another volume, 422 for a side it does not have."""
        return edit_call(
            lambda: services.pick_compare(settings, vid, body.run_id, body.choice, body.line_picks)
        )

    @r.get("/series/{series_id}/queue/plan")
    def series_queue_plan(
        series_id: int, mode: planning.RunMode = "pipeline"
    ) -> planning.QueuePlan:
        """What "translate whole series" has left: volumes, cost range, readiness, per mode."""
        return store_call(lambda: planning.queue_plan(settings, series_id, mode=mode))

    @r.post("/series/{series_id}/queue")
    def series_queue(series_id: int, body: QueueBody) -> JobStarted:
        """Translate the series volume by volume (job kind ``series-queue``), stopping at the
        first notebook not yet approved; ``mode="auto"`` runs the full automatic pipeline per
        volume (job kind ``series-auto``, ADR-0025). 409 when a volume of the series runs a job
        or a model is not connected; while it runs, volume jobs of the series get 409 too."""
        job_id, created = store_call(
            lambda: start_series_queue(
                manager,
                settings,
                series_id,
                body.budget_usd,
                body.mode,
                told_free=body.export_only,
                asked=body.volume_ids,
            )
        )
        return JobStarted(job_id=job_id, already_running=not created)

    @r.get("/jobs")
    def jobs(
        before_id: Annotated[int | None, Query(ge=1)] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> services.JobPage:
        """Every volume's jobs, newest first."""
        return services.job_history(settings, before_id=before_id, limit=limit)

    @r.get("/jobs/{job_id}")
    def job(job_id: int) -> repo.JobRow:
        def read() -> repo.JobRow:
            with open_db(settings.db_path) as conn:
                return repo.get_job(conn, job_id)

        return store_call(read)

    @r.get("/jobs/{job_id}/log")
    def job_log(
        job_id: int,
        before_id: Annotated[int | None, Query(ge=1)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 200,
    ) -> JobLogPage:
        """The job's progress history, newest page first, for the run monitor."""

        def read() -> JobLogPage:
            with open_db(settings.db_path) as conn:
                repo.get_job(conn, job_id)
                entries, has_more = repo.list_job_log(
                    conn, job_id, before_id=before_id, limit=limit
                )
            return JobLogPage(entries=entries, has_more=has_more)

        return store_call(read)

    @r.get("/jobs/{job_id}/calls")
    def job_calls(
        job_id: int,
        failed: bool = False,
        before_id: Annotated[int | None, Query(ge=1)] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> services.CallPage:
        """The model calls made while the job ran, newest first, and what they add up to."""
        return store_call(
            lambda: services.job_calls(
                settings, job_id, failed=failed, before_id=before_id, limit=limit
            )
        )

    @r.post("/jobs/{job_id}/report")
    def job_report(job_id: int) -> services.SavedExport:
        """Save a plain-text report of the run into Downloads, to read and attach to an issue:
        no keys, no text of the book, no name from this library."""
        return store_call(lambda: services.save_report(settings, job_id))

    @r.get("/volumes/{vid}/failed-lines")
    def failed_lines(vid: int) -> list[services.FailedLine]:
        """Lines no model could translate, with the tries that were refused and why."""
        return store_call(lambda: services.failed_lines(settings, vid))

    @r.post("/jobs/{job_id}/stop")
    def job_stop(job_id: int) -> repo.JobRow:
        """Asks the job to stop at its next checkpoint; the row turns ``cancelled`` later. A job
        that another window runs is asked too; 409 when it cannot be (``job_other_window``) or
        when the job has ended but its result cannot be written yet (``job_not_saved``)."""
        return store_call(lambda: manager.stop(job_id))

    @r.get("/volumes/{vid}/route")
    def route(vid: int) -> services.RouteView:
        return route_call(lambda: services.route_view(settings, vid))

    @r.put("/volumes/{vid}/route")
    def route_put(vid: int, body: RouteBody) -> services.RouteView:
        """Switch the running job's models from its next scene on (ADR-0008); 409 when no
        translate-like job of this volume runs in this process."""
        return route_call(lambda: services.switch_route(settings, vid, body.models))
