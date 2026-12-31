"""What each job kind does, and starting one after its checks."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal, get_args

from yomiflow.infra.llm.types import Thinking
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.interfaces.web.jobs.manager import JobFn, JobManager, Outcome, Progress, resumable
from yomiflow.usecases import comparing, pipeline, planning, services
from yomiflow.usecases.config import Settings

JobKind = Literal[
    "prescan",
    "translate",
    "scene",
    "bible-retranslate",
    "qa",
    "pronoun-fix",
    "refine",
    "auto-review",  # editor refine + bounded Auto-Resolve + consistency + audit (ADR-0023)
    "resolve-issues",  # bounded Auto-Resolve over open QA issues (ADR-0023)
    "segments",
    "pipeline",
    "auto",  # the pipeline with the notebook approved and the AI review/redo cycle (ADR-0025)
    "sample",  # a trial: read ahead, translate the first real chapter, check it
    "reference-learn",  # names, terms and address words from the user's translation (ADR-0017)
    "caption",
    "notebook-suggest",  # changes to the notebook the reader asked a model for (ADR-0014)
    "compare",  # the sample chapter by two to six models, judged blind (ADR-0020)
]
JOB_KINDS: frozenset[str] = frozenset(get_args(JobKind))


class UnknownJobError(ValueError):
    """Not a job kind, or a kind missing what it needs (``scene`` without a scene id)."""


@dataclass(frozen=True)
class LineSelection:
    """What a ``segments`` job redoes: picked lines and/or every line with an open QA code."""

    segment_ids: tuple[int, ...] = ()
    issue_code: str | None = None
    note: str = ""  # why the lines are redone, sent to the model ("" = their QA findings)
    preview: bool = False

    def empty(self) -> bool:
        return not self.segment_ids and not self.issue_code


@dataclass(frozen=True)
class CompareSpec:
    """The models (``provider:model``) a ``compare`` job translates the sample with."""

    routes: tuple[str, ...]
    budget_usd: float | None = None  # this run's cap on top of the volume's own
    efforts: tuple[Thinking | None, ...] = ()  # of each route; None: as it would translate


@dataclass(frozen=True)
class _Job:
    """What one job is asked to do, and how it reports and hears of a stop."""

    settings: Settings
    vid: int
    kind: str
    progress: Progress
    cancel: threading.Event
    scene_id: int | None
    chars: str
    lines: LineSelection | None
    review_characters: bool
    compare: CompareSpec | None
    export_only: bool
    request: str
    model: str | None  # the one the reader agreed to pay


def _prescan(job: _Job) -> Outcome:
    b = services.prescan(job.settings, job.vid, progress=job.progress, cancel=job.cancel)
    failed = services.prescan_map_failures(job.settings, job.vid)
    warn = f"; map lỗi ở chương {failed}, chạy lại Pha 1 để thử lại" if failed else ""
    counts: dict[str, int | str] = {"characters": len(b.characters), "edges": len(b.edges)}
    if failed:
        counts["chapters"] = ", ".join(map(str, failed))
    return Outcome(
        "prescan_partial" if failed else "prescan",
        f"bible: {len(b.characters)} nhân vật, {len(b.edges)} cạnh{warn}",
        counts,
    )


def _translate(job: _Job) -> Outcome:
    st = services.translate(job.settings, job.vid, progress=job.progress, cancel=job.cancel)
    return Outcome(
        "translate",
        f"dịch {st.segments_written}, cache {st.segments_cached}, lỗi {st.segments_failed}",
        {
            "written": st.segments_written,
            "cached": st.segments_cached,
            "failed": st.segments_failed,
        },
    )


def _scene(job: _Job) -> Outcome:
    assert job.scene_id is not None  # job_fn refuses such a job
    st = services.retranslate_scene(
        job.settings, job.scene_id, progress=job.progress, cancel=job.cancel
    )
    return Outcome(
        "scene",
        f"dịch lại cảnh: {st.segments_written} đoạn, lỗi {st.segments_failed}",
        {"written": st.segments_written, "failed": st.segments_failed},
    )


def _bible_retranslate(job: _Job) -> Outcome:
    ids = {c for c in job.chars.split(",") if c}
    rb = services.retranslate_for_bible(
        job.settings, job.vid, ids, progress=job.progress, cancel=job.cancel
    )
    return Outcome(
        "bible_retranslate",
        f"dịch lại {rb.scenes} cảnh bị ảnh hưởng, lỗi {rb.segments_failed} đoạn",
        {"scenes": rb.scenes, "failed": rb.segments_failed},
    )


def _pronoun_fix(job: _Job) -> Outcome:
    st = services.fix_pronouns(job.settings, job.vid, progress=job.progress, cancel=job.cancel)
    return Outcome(
        "pronoun_fix",
        f"sửa xưng hô: {st.segments_written} đoạn, lỗi {st.segments_failed}",
        {"written": st.segments_written, "failed": st.segments_failed},
    )


def _refine(job: _Job) -> Outcome:
    st = services.refine(job.settings, job.vid, progress=job.progress, cancel=job.cancel)
    return Outcome(
        "refine",
        f"biên tập lại: sửa {st.segments_written} đoạn, lỗi {st.segments_failed}",
        {"written": st.segments_written, "failed": st.segments_failed},
    )


def _auto_review(job: _Job) -> Outcome:
    rep = services.auto_review(job.settings, job.vid, progress=job.progress, cancel=job.cancel)
    numbers: dict[str, int | str] = {
        "fixed": rep.auto_fixed + rep.editor_edits,
        "dismissed": rep.auto_dismissed,
        "escalated": rep.escalated,
        "open": rep.open_issues,
    }
    did = (
        f"sửa {rep.auto_fixed + rep.editor_edits}, "
        f"bỏ qua {rep.auto_dismissed}, còn {rep.open_issues}"
    )
    if rep.read is not None:
        majors, minors = rep.read.count("major"), rep.read.count("minor")
        numbers |= {
            "major": majors,
            "minor": minors,
            "read": rep.read.lines_read,
            "lines": rep.read.lines_total,
        }
        return Outcome(
            "auto_review_read",
            f"tổng duyệt AI: đọc {rep.read.lines_read}/{rep.read.lines_total} dòng, "
            f"{majors} lỗi nặng, {minors} lỗi nhẹ · {did}",
            numbers,
        )
    missed = rep.chapters_unscored
    if missed:
        numbers["unscored"] = missed
    if rep.overall_score is None:
        return Outcome(
            "auto_review_unscored",
            f"tổng duyệt AI: model không chấm được điểm ({missed} chương) · {did}",
            numbers,
        )
    numbers["score"] = rep.overall_score
    return Outcome(
        "auto_review_partial" if missed else "auto_review",
        f"tổng duyệt AI: {rep.overall_score}/100 · {did}"
        + (f"; {missed} chương chưa chấm được" if missed else ""),
        numbers,
    )


def _resolve_issues(job: _Job) -> Outcome:
    acts, rejected, rounds_run = services.resolve_issues(
        job.settings, job.vid, progress=job.progress, cancel=job.cancel
    )
    fixed = sum(1 for a in acts if a.action == "fix")
    dismissed = sum(1 for a in acts if a.action == "dismiss")
    escalated = sum(1 for a in acts if a.action == "escalate")
    return Outcome(
        "resolve_issues",
        f"tự xử lý QA ({rounds_run} lượt): sửa {fixed}, bỏ qua {dismissed}, "
        f"chờ xem {escalated}, từ chối {rejected}",
        {
            "rounds": rounds_run,
            "fixed": fixed,
            "dismissed": dismissed,
            "escalated": escalated,
            "rejected": rejected,
        },
    )


def _segments(job: _Job) -> Outcome:
    lines = job.lines
    assert lines is not None
    preview: list[str] | None = [] if lines.preview else None
    st = services.retranslate_segments(
        job.settings,
        job.vid,
        list(lines.segment_ids),
        issue_code=lines.issue_code,
        note=lines.note,
        preview=preview,
        progress=job.progress,
        cancel=job.cancel,
    )
    skipped = st.skipped_locked + st.skipped_untranslated + st.skipped_missing
    if not st.segments_sent and skipped:
        # Nothing was sent: say why rather than "dịch lại 0 dòng".
        return Outcome(
            "segments_skipped",
            f"không dịch lại dòng nào: {st.skipped_locked} đã sửa tay, "
            f"{st.skipped_untranslated} chưa dịch, {st.skipped_missing} không thuộc tập",
            {
                "locked": st.skipped_locked,
                "untranslated": st.skipped_untranslated,
                "missing": st.skipped_missing,
            },
        )
    if preview:
        return Outcome(
            "segments", "đã dịch thử một dòng", {"written": 0, "failed": 0, "preview": preview[0]}
        )
    return Outcome(
        "segments",
        f"dịch lại {st.segments_written} dòng, lỗi {st.segments_failed}",
        {"written": st.segments_written, "failed": st.segments_failed},
    )


def _compare(job: _Job) -> Outcome:
    compare = job.compare
    assert compare is not None
    run = comparing.compare(
        job.settings,
        job.vid,
        compare.routes,
        efforts=compare.efforts,
        budget_usd=compare.budget_usd,
        progress=job.progress,
        cancel=job.cancel,
    )
    # No model names here: the job row is on screen before the reader picks.
    return Outcome(
        "compare",
        f"so sánh {len(run.labels)} model trên “{run.chapter}”: chọn bản hay nhất để biết "
        "model nào",
        {"chapter": run.chapter, "run": run.run_id, "models": len(run.labels)},
    )


def _auto(job: _Job) -> Outcome:
    auto = pipeline.run_auto(
        job.settings, job.vid, export_only=job.export_only, progress=job.progress, cancel=job.cancel
    )
    if auto.stopped_on_errors:
        return Outcome(
            "pipeline_failed",
            f"dừng sau bước dịch: {auto.failed} đoạn lỗi; bấm dịch tiếp để thử lại",
            {"failed": auto.failed},
        )
    auto_counts: dict[str, int | str] = {
        "written": auto.written,
        "fixed": auto.fixed,
        "dismissed": auto.dismissed,
        "escalated": auto.escalated,
        "open": auto.open_issues,
        "redo_written": auto.redo_written,
        "file": auto.file,
    }
    if auto.score is not None:
        auto_counts["score"] = auto.score
    did = (
        f"dịch {auto.written} đoạn, AI sửa {auto.fixed}, "
        f"dịch lại {auto.redo_written}, còn {auto.open_issues} chỗ cần xem"
    )
    # auto_done and auto_done_open are jobs from before the run exported the book itself.
    if auto.to_check:
        auto_counts |= {"left": auto.left, "warnings": auto.warnings}
        return Outcome(
            "auto_exported_check",
            f"đã xuất {auto.file}, cần xem lại: {auto.left} đoạn giữ nguyên bản gốc, "
            f"{auto.warnings} cảnh báo về tệp: {did}",
            auto_counts,
        )
    if auto.failed:
        auto_counts["failed"] = auto.failed
        return Outcome(
            "auto_exported_missing",
            f"đã xuất {auto.file}, còn {auto.failed} đoạn chưa dịch được: {did}",
            auto_counts,
        )
    return Outcome(
        "auto_exported_open" if auto.open_issues else "auto_exported",
        f"đã xuất {auto.file}: {did}",
        auto_counts,
    )


def _pipeline(job: _Job) -> Outcome:
    """``pipeline``, and ``sample``: its first steps on one chapter."""
    sample = services.sample_chapter(job.settings, job.vid) if job.kind == "sample" else None
    res = pipeline.run(
        job.settings,
        job.vid,
        review_characters=job.review_characters,
        chapter_ids=[sample.chapter_id] if sample is not None else None,
        progress=job.progress,
        cancel=job.cancel,
    )
    if res.stopped_for_review:
        if n := services.flagged_pairs(job.settings, job.vid):
            return Outcome(
                "pipeline_review_pairs",
                f"chờ xem {n} cặp xưng hô bị đánh dấu ở trang Sổ tay, "
                "duyệt sổ tay rồi bấm dịch tiếp",
                {"pairs": n},
            )
        return Outcome("pipeline_review", "chờ xem nhân vật: duyệt sổ tay rồi bấm dịch tiếp")
    if sample is not None:
        return Outcome(
            "sample",
            f"dịch thử “{sample.title}”: {res.written} đoạn, lỗi {res.failed}",
            {"chapter": sample.title, "written": res.written, "failed": res.failed},
        )
    if res.stopped_on_errors:
        return Outcome(
            "pipeline_failed",
            f"dừng sau bước dịch: {res.failed} đoạn lỗi; bấm dịch tiếp để thử lại",
            {"failed": res.failed},
        )
    if res.failed:
        return Outcome(
            "pipeline_done_missing",
            f"xong: dịch {res.written} đoạn, còn {res.failed} đoạn chưa dịch được",
            {"written": res.written, "failed": res.failed},
        )
    return Outcome("pipeline_done", f"xong: dịch {res.written} đoạn", {"written": res.written})


def _reference_learn(job: _Job) -> Outcome:
    lr = services.learn_from_reference(
        job.settings, job.vid, progress=job.progress, cancel=job.cancel
    )
    return Outcome(
        "reference_learn",
        f"học từ bản dịch: thêm {lr.added}, cập nhật {lr.updated}, "
        f"khớp {lr.confirmed}, gợi ý {lr.proposals}",
        {
            "added": lr.added,
            "updated": lr.updated,
            "confirmed": lr.confirmed,
            "proposals": lr.proposals,
            "failed": lr.failed_batches,
        },
    )


def _notebook_suggest(job: _Job) -> Outcome:
    seen = services.suggest_changes(
        job.settings,
        job.vid,
        job.request,
        model=job.model,
        progress=job.progress,
        cancel=job.cancel,
    )
    n = len(seen.proposal.entries) if seen.proposal else 0
    return Outcome("notebook_suggest", f"đề xuất {n} mục cho sổ tay, chờ bạn chọn", {"entries": n})


def _caption(job: _Job) -> Outcome:
    text = services.translate_caption(job.settings, job.vid, job.request, cancel=job.cancel)
    return Outcome("caption", "Đã dịch chữ trong ảnh", {"preview": text})


def _qa(job: _Job) -> Outcome:
    issues = len(services.qa(job.settings, job.vid))
    return Outcome("qa", f"{issues} vấn đề", {"issues": issues})


_WORK: dict[str, Callable[[_Job], Outcome]] = {
    "prescan": _prescan,
    "translate": _translate,
    "scene": _scene,
    "bible-retranslate": _bible_retranslate,
    "qa": _qa,
    "pronoun-fix": _pronoun_fix,
    "refine": _refine,
    "auto-review": _auto_review,
    "resolve-issues": _resolve_issues,
    "segments": _segments,
    "pipeline": _pipeline,
    "auto": _auto,
    "sample": _pipeline,
    "reference-learn": _reference_learn,
    "notebook-suggest": _notebook_suggest,
    "caption": _caption,
    "compare": _compare,
}


def job_fn(
    settings: Settings,
    vid: int,
    kind: str,
    *,
    scene_id: int | None = None,
    chars: str = "",
    lines: LineSelection | None = None,
    review_characters: bool = False,
    compare: CompareSpec | None = None,
    start_over: services.StartOver | None = None,
    export_only: bool = False,
    request: str = "",
    model: str | None = None,
) -> JobFn:
    """The work behind a job kind, for ``/api/v1`` (serve, sidecar)."""
    if (
        kind not in JOB_KINDS
        or (kind == "scene" and scene_id is None)
        or (kind == "segments" and (lines is None or lines.empty()))
        or (
            lines is not None
            and lines.preview
            and (kind != "segments" or len(lines.segment_ids) != 1 or lines.issue_code is not None)
        )
        or (kind == "compare" and compare is None)
        or (kind in ("caption", "notebook-suggest") and not request.strip())
        or (start_over is not None and kind not in ("pipeline", "auto"))
    ):
        raise UnknownJobError(f"loại việc không hợp lệ: {kind}")

    def work(progress: Progress, cancel: threading.Event) -> Outcome:
        return _WORK[kind](
            _Job(
                settings=settings,
                vid=vid,
                kind=kind,
                progress=progress,
                cancel=cancel,
                scene_id=scene_id,
                chars=chars,
                lines=lines,
                review_characters=review_characters,
                compare=compare,
                export_only=export_only,
                request=request,
                model=model,
            )
        )

    once = resumable(work) if kind in {"pipeline", "auto", "translate", "prescan"} else work

    def run(progress: Progress, cancel: threading.Event) -> Outcome:
        if start_over is not None:
            services.start_over(settings, vid, start_over)
        return once(progress, cancel)

    return run


def start_checked(
    manager: JobManager,
    settings: Settings,
    vid: int,
    kind: str,
    *,
    scene_id: int | None = None,
    chars: str = "",
    lines: LineSelection | None = None,
    review_characters: bool = False,
    compare: CompareSpec | None = None,
    start_over: services.StartOver | None = None,
    request: str = "",
    model: str | None = None,
) -> tuple[int, bool]:
    """Start a job on an active volume → ``(job id, created)``; NotFoundError for an unknown
    id, StoreError for an archived one (an old tab must not spend money on a replaced
    volume), ModelNotReadyError (a StoreError) when a model it needs has no key yet,
    UnknownJobError."""
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, vid)
    export_only = kind == "auto" and start_over is None and services.models_done(settings, vid)
    fn = job_fn(
        settings,
        vid,
        kind,
        scene_id=scene_id,
        chars=chars,
        lines=lines,
        review_characters=review_characters,
        compare=compare,
        start_over=start_over,
        export_only=export_only,
        request=request,
        model=model,
    )
    if compare is not None:
        # Identical, free or malformed models are refused even while another job runs.
        routes = services.compare_routes(settings, compare.routes, compare.efforts)
        choices = [r.choice for r in routes]
    if manager.running(vid) is None and not export_only:
        # A missing key would only fail inside the job, after the cost question; say it now.
        # A running job is returned as is below, whatever its models.
        if kind == "caption":
            services.require_caption_model(settings)
        stages = _stages_for(settings, vid, kind)
        if start_over == "reread":
            stages = (*stages, *(s for s in services.PRESCAN_STAGES if s not in stages))
        services.require_ready(settings, stages)
        if (
            kind in ("auto", "auto-review", "resolve-issues")
            or (kind == "refine" and settings.refine_mode != "session")
            # Not "sample": a trial stops before editing and the AI review (pipeline.SAMPLE_STEPS).
            or (kind == "pipeline" and (settings.auto_review or settings.refine_mode != "session"))
        ):
            services.require_review_ready(settings)
        if compare is not None:
            services.require_compare_ready(settings, choices)
    return manager.start_or_get(vid, kind, fn)


def _stages_for(settings: Settings, vid: int, kind: str) -> tuple[services.PaidStage, ...]:
    if kind == "qa":
        return ()  # checks only, no model
    if kind == "prescan":
        return services.PRESCAN_STAGES
    if kind in ("pipeline", "auto", "sample"):
        return planning.paid_stages(settings, vid)
    if kind == "reference-learn":
        return ("prescan_map",)
    if kind == "notebook-suggest":
        return ("prescan_reduce",)
    if kind == "compare":
        return comparing.compare_stages(settings, vid)  # plus its own models
    if kind in ("auto-review", "resolve-issues"):
        return ()  # checked via services.require_review_ready above
    return ("translate",)  # every redo, pronoun fix and refine (session) use it
