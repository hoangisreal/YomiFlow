"""One button, one cost question: read ahead → translate → fix pronouns → edit → check.

The desktop app's main flow (ADR-0013): the reader confirms the cost once and the steps run in
the background. Each step is the existing use case with its own volume lock and
``volume_budget``, so the spend cap holds across the whole run and a step that is already done
costs nothing (Phase 1 checkpoints, the translation cache, refine's per-scene tags). Progress
messages read
``"<n>/<total> <step>: <detail>"`` so the page can show the step list without a new column.

Two modes (ADR-0025): :func:`run` stops for the reader's notebook review and leaves the AI
review to the reader's settings; :func:`run_auto` never stops, approves the notebook itself,
and ends with a bounded AI review/redo cycle over the QA findings that remain. Both share the
steps, checkpoints and progress protocol.

Known limits: each step takes the volume lock on its own (a CLI run can slip in between and
the next step then fails, at no cost); repair/fallback calls made inside a later step are
counted under "translate" in :func:`yomiflow.usecases.planning.step_costs`.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from yomiflow.engines.translate.audit import AuditReport
from yomiflow.infra.llm.errors import LLMError
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import NotFoundError, StoreError
from yomiflow.shared.errors import Cancelled, coded
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.export import ExportReport
from yomiflow.usecases.planning import AUTO_REDO_ROUNDS, STEPS, Step, _needs_prescan


class PipelineError(StoreError):
    """The run stopped on purpose (a partial bible); the message says what to do."""


AUTO_STEPS: tuple[Step, ...] = (*STEPS, "export")  # automatic mode ends with the book itself
SAMPLE_STEPS: tuple[Step, ...] = ("prescan", "translate", "qa")  # a trial chapter (run())
LABELS: dict[Step, str] = {
    "prescan": "Đọc trước",
    "translate": "Dịch",
    "pronoun-fix": "Soát xưng hô",
    "refine": "Biên tập lại",
    "qa": "Soát lỗi",
    "export": "Xuất EPUB",
}
# Share of the progress bar per step, from measured run times (docs/BENCHMARK.md).
_WEIGHT: dict[Step, float] = {
    "prescan": 0.12,
    "translate": 0.6,
    "pronoun-fix": 0.08,
    "refine": 0.17,
    "qa": 0.03,
}
# Automatic mode: the check step also carries the AI review and the bounded redo pass.
AUTO_WEIGHT: dict[Step, float] = {
    "prescan": 0.1,
    "translate": 0.45,
    "pronoun-fix": 0.07,
    "refine": 0.15,
    "qa": 0.22,
    "export": 0.01,
}

AUTO_REVIEW_MAX_ROUNDS = 2  # Auto-Resolve rounds before the redo pass

Progress = Callable[[float, str], None]


class PipelineResult(BaseModel):
    steps_done: list[Step]
    stopped_for_review: bool  # stopped after reading ahead so the reader checks characters
    written: int  # lines translated; the later steps rewrite some of them again
    failed: int  # lines no model could translate; the export keeps the original there
    stopped_on_errors: bool = False  # too many of them: the later steps did not run


class AutoResult(BaseModel):
    """What :func:`run_auto` did; the review counters come from its one audit report."""

    steps_done: list[Step]
    written: int
    failed: int  # as in PipelineResult
    stopped_on_errors: bool = False
    file: str = ""  # name of the exported EPUB
    left: int = 0  # lines that book keeps in the original, ``failed`` included
    warnings: int = 0  # what the check of the written file found
    to_check: bool = False  # the book lacks something that ``failed`` does not tell
    fixed: int = 0
    dismissed: int = 0
    escalated: int = 0
    rejected: int = 0
    redo_written: int = 0
    redo_rounds: int = 0
    open_issues: int = 0
    score: int | None = None
    verdict: str | None = None


def run(
    settings: Settings,
    volume_id: int,
    *,
    review_characters: bool = False,
    chapter_ids: list[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> PipelineResult:
    """Run the steps in order; ``review_characters`` stops after reading ahead.

    ``chapter_ids`` is a trial run: read ahead over the whole volume as usual (names and address
    need it), translate only those chapters, then check them. Fixing pronouns and editing wait for
    the full run, which keeps the lines already translated.
    """
    if chapter_ids is not None and not chapter_ids:
        raise ValueError("lượt dịch thử cần ít nhất một chương")
    steps = SAMPLE_STEPS if chapter_ids else STEPS
    total = len(steps)
    done: list[Step] = []
    base = 0.0
    written = failed = 0
    scale = sum(_WEIGHT[s] for s in steps)  # a trial run's fewer steps still fill the bar

    def stepper(i: int, step: Step) -> Progress:
        def report(frac: float, detail: str) -> None:
            if progress is not None:
                share = _WEIGHT[step] / scale
                progress(min(1.0, base + share * frac), f"{i}/{total} {LABELS[step]}: {detail}")

        return report

    for i, step in enumerate(steps, start=1):
        if cancel is not None and cancel.is_set():
            # Not a silent "done": the job must show it stopped before the remaining steps.
            raise Cancelled
        report = stepper(i, step)
        report(0.0, "bắt đầu")
        if step == "prescan":
            if _needs_prescan(settings, volume_id):
                services.prescan(settings, volume_id, progress=report, cancel=cancel)
                if failed_maps := services.prescan_map_failures(settings, volume_id):
                    # A partial bible would translate names and pronouns wrong: stop and say so.
                    raise coded(
                        PipelineError(
                            f"đọc trước lỗi ở chương {failed_maps}; bấm dịch lại để thử lại"
                        ),
                        "prescan_failed",
                        chapters=str(failed_maps),
                    )
            # Pairs a cue or the editor doubted stop the run even unasked: a wrong pair costs a
            # retranslate of every scene the two share (ADR-0004).
            wait = review_characters or services.flagged_pairs(settings, volume_id) > 0
            if wait and not _approved(settings, volume_id):
                done.append(step)
                return PipelineResult(steps_done=done, stopped_for_review=True, written=0, failed=0)
            # The one confirmation covered this: proposed pairs stay proposed for the next
            # volume to refine, as the unattended queue does. A trial's question covered only
            # the trial: the reader still reviews (or the full run approves) the notebook.
            if not chapter_ids:
                services.approve_bible(settings, volume_id, confirm_edges=False)
        elif step == "translate":
            st = services.translate(
                settings, volume_id, chapter_ids=chapter_ids, progress=report, cancel=cancel
            )
            written += st.segments_written
            failed += st.segments_failed
            if chapter_ids and failed:
                done.append(step)  # a trial shows what this model does: nothing more to run
                return PipelineResult(
                    steps_done=done, stopped_for_review=False, written=written, failed=failed
                )
            if services.too_many_failed(settings, volume_id, failed):
                # Fixing and editing a half-translated volume pays early for scenes that will
                # be translated again; stop here like the queue does. A few lines do not stop it.
                done.append(step)
                return PipelineResult(
                    steps_done=done,
                    stopped_for_review=False,
                    written=written,
                    failed=failed,
                    stopped_on_errors=True,
                )
        elif step == "pronoun-fix":
            _fix_new_pronouns(settings, volume_id, progress=report, cancel=cancel)
        elif step == "refine":
            services.refine(
                settings,
                volume_id,
                mode=settings.refine_mode,
                progress=report,
                cancel=cancel,
            )
        else:
            services.qa(settings, volume_id, chapter_ids=chapter_ids)
            if settings.auto_review and not chapter_ids:
                report(0.5, "tổng duyệt AI")
                _review(settings, volume_id, only_if_changed=True, progress=report, cancel=cancel)
        report(1.0, "xong")
        base += _WEIGHT[step] / scale
        done.append(step)
    return PipelineResult(steps_done=done, stopped_for_review=False, written=written, failed=failed)


def run_auto(
    settings: Settings,
    volume_id: int,
    *,
    export_only: bool = False,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> AutoResult:
    """One button, no stops: the same steps, the notebook approved, AI review with a redo pass.

    The review cycle is skipped when its audit is already current (``auto_cycle_current``), so a
    rerun after a stop does not pay for the audit again. Too many failed lines stop after
    translate, and a partial notebook stops before it, as in pipeline mode; a few lines stay in the
    original and are listed. The run ends with the EPUB in the library's folder (ADR-0025); when
    that is all an earlier run left to do, it is all this one does.

    ``export_only``: that is what the reader was told, so no key, price or budget was asked about.
    When a line has changed since, the run stops instead of paying.
    """
    if export_only and not services.models_done(settings, volume_id):
        raise services.export_only_changed()
    book_only = export_only or services.only_export_left(settings, volume_id)
    steps: tuple[Step, ...] = ("qa", "export") if book_only else AUTO_STEPS
    total = len(steps)
    done: list[Step] = []
    base = 0.0
    written = failed = 0
    if book_only:
        with open_db(settings.db_path) as conn:
            failed = len(repo.last_failures(conn, volume_id))
    book: ExportReport | None = None
    scale = sum(AUTO_WEIGHT[s] for s in steps)
    review: AuditReport | None = None
    qa_open: int | None = None

    def stepper(i: int, step: Step) -> Progress:
        def say(frac: float, detail: str) -> None:
            if progress is not None:
                share = AUTO_WEIGHT[step] / scale
                progress(min(1.0, base + share * frac), f"{i}/{total} {LABELS[step]}: {detail}")

        return say

    for i, step in enumerate(steps, start=1):
        if cancel is not None and cancel.is_set():
            raise Cancelled
        say = stepper(i, step)
        say(0.0, "bắt đầu")
        if step == "prescan":
            if _needs_prescan(settings, volume_id):
                services.prescan(settings, volume_id, progress=say, cancel=cancel)
                if failed_maps := services.prescan_map_failures(settings, volume_id):
                    # Translating with a partial notebook is never worth the retry (invariant).
                    raise coded(
                        PipelineError(
                            f"đọc trước lỗi ở chương {failed_maps}; bấm dịch lại để thử lại"
                        ),
                        "prescan_failed",
                        chapters=str(failed_maps),
                    )
            # Automatic mode approves the notebook itself; flagged pairs stay flagged (ADR-0025).
            services.approve_bible(settings, volume_id, confirm_edges=False)
        elif step == "translate":
            st = services.translate(settings, volume_id, progress=say, cancel=cancel)
            written += st.segments_written
            failed += st.segments_failed
            if services.too_many_failed(settings, volume_id, failed):
                done.append(step)
                return AutoResult(
                    steps_done=done, written=written, failed=failed, stopped_on_errors=True
                )
        elif step == "pronoun-fix":
            _fix_new_pronouns(settings, volume_id, progress=say, cancel=cancel)
        elif step == "refine":
            services.refine(
                settings,
                volume_id,
                mode=settings.refine_mode,
                progress=say,
                cancel=cancel,
            )
        elif step == "export":
            book = _export(settings, volume_id)
        else:
            qa_open = len(services.qa(settings, volume_id))
            # A line edited since this run began does not turn writing the book into a paid review.
            if not book_only and not services.auto_cycle_current(settings, volume_id):
                say(0.05, "tổng duyệt AI")
                review = _review(
                    settings,
                    volume_id,
                    max_rounds=AUTO_REVIEW_MAX_ROUNDS,
                    redo_rounds=AUTO_REDO_ROUNDS,
                    auto_cycle=True,
                    progress=say,
                    cancel=cancel,
                )
        say(1.0, "xong")
        base += AUTO_WEIGHT[step] / scale
        done.append(step)
    skipped_cycle = review is None
    if review is None:
        review = services.last_review_report(settings, volume_id).report
    # A skipped cycle reports the audit's counts, but the open count follows the QA it just ran
    # (a QA rule may have changed since that audit without rewriting any line).
    unseen = review.unseen if review is not None else 0
    open_issues = unseen + (
        qa_open
        if skipped_cycle and qa_open is not None
        else review.open_issues
        if review is not None
        else 0
    )
    return AutoResult(
        steps_done=done,
        written=written,
        failed=failed,
        file=Path(book.output).name if book is not None else "",
        left=book.left_in_original if book is not None else 0,
        warnings=book.new_warnings if book is not None else 0,
        to_check=book is not None and _needs_a_look(book, failed),
        fixed=review.auto_fixed if review is not None else 0,
        dismissed=review.auto_dismissed if review is not None else 0,
        escalated=review.escalated if review is not None else 0,
        rejected=review.rejected if review is not None else 0,
        redo_written=review.redo_written if review is not None else 0,
        redo_rounds=review.redo_rounds if review is not None else 0,
        open_issues=open_issues,
        score=review.overall_score if review is not None else None,
        verdict=str(review.verdict) if review is not None else None,
    )


def _needs_a_look(book: ExportReport, failed: int) -> bool:
    apart = book.mismatched or book.failed or book.new_warnings
    return bool(apart or (book.left_in_original and not failed))


def _export(settings: Settings, volume_id: int) -> ExportReport:
    """Write the volume's EPUB into the library's folder."""
    try:
        return services.export(settings, volume_id)
    except OSError as exc:
        # filename2: the book itself when it is the temporary file that cannot take its place.
        path = str(exc.filename2 or exc.filename or settings.out_dir)
        reason = str(exc.strerror or exc)
        if isinstance(exc, PermissionError):  # the last export is open in a reader (Windows)
            raise coded(
                PipelineError(
                    f"đã dịch xong nhưng không ghi được {path} ({reason}); đóng file nếu đang "
                    "mở rồi xuất lại"
                ),
                "auto_export_locked",
                path=path,
                reason=reason,
            ) from exc
        raise coded(
            PipelineError(f"đã dịch xong nhưng chưa xuất được EPUB: {path} ({reason})"),
            "auto_export_failed",
            path=path,
            reason=reason,
        ) from exc


def run_auto_queue(
    settings: Settings,
    series_id: int,
    *,
    only: Collection[int] | None = None,
    export_only: Collection[int] = (),
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    series_budget_usd: float | None = None,
    on_step: Callable[[int, services.QueueStep], None] | None = None,
) -> services.QueueResult:
    """The automatic mode of "translate whole series" (ADR-0025): the full run per volume.

    The series budget caps every volume and every run, as in the pipeline queue. A volume that
    stopped on failed lines or an error stops the queue and is reported with its cause.
    ``export_only``: volumes the reader was told would only get their EPUB (:func:`run_auto`).
    """
    todo = services.queue_volumes(settings, series_id, mode="auto")
    if only is not None:
        todo = [v for v in todo if v.id in only]
    result = services.QueueResult()
    for vol in todo:
        if services.queue_finished(settings, vol.id, mode="auto"):
            continue
        # Writing the book costs nothing: a budget that is used up does not stop it.
        book_only = vol.id in export_only or services.only_export_left(settings, vol.id)
        try:
            run = (
                settings
                if book_only
                else services.within_series_budget(settings, series_id, vol.id, series_budget_usd)
            )
            if on_step is not None:
                on_step(vol.id, "auto")
            done = run_auto(run, vol.id, export_only=book_only, progress=progress, cancel=cancel)
        except (LLMError, StoreError, Cancelled) as exc:
            error = str(exc)
            if isinstance(exc, NotFoundError):
                error = f"không tìm thấy {error}"
            result.failed, result.error = vol.id, error
            result.cause = exc
            return result
        if done.stopped_on_errors:
            result.failed = vol.id
            result.segments_failed = done.failed
            result.error = f"{done.failed} đoạn bị lỗi; chạy lại hàng đợi để thử lại"
            return result
        result.translated.append(vol.id)
        result.open_issues += done.open_issues
        result.missing += done.failed
        if done.to_check:
            result.to_check.append(vol.id)
    return result


_FIXED_EVENT = "pipeline.pronoun_fixed"


def _open_pronouns(conn: sqlite3.Connection, volume_id: int) -> dict[int, str]:
    """Each line with an open pronoun warning, and its text."""
    flagged = sorted(
        {
            i.segment_id
            for i in repo.list_qa_issues(conn, volume_id=volume_id)
            if i.code == "pronoun" and i.segment_id is not None
        }
    )
    trs = repo.get_translations(conn, flagged)
    return {sid: trs[sid].text if sid in trs else "" for sid in flagged}


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:24]


def _asked_pronouns(
    conn: sqlite3.Connection, volume_id: int, flagged: dict[int, str]
) -> dict[int, str]:
    """Digest of each line the model was asked about, as it was left then."""
    last = repo.latest_event(conn, volume_id=volume_id, kind=_FIXED_EVENT) or {}
    if "state" not in last:
        return {int(sid): text for sid, text in last.get("lines", {}).items()}
    # Up to 0.6.2 there was one digest of all of them: the same lines were asked, or unknown ones.
    same = last["state"] == _digest("\x1e".join(f"{i}\x1f{text}" for i, text in flagged.items()))
    return {sid: _digest(text) for sid, text in flagged.items()} if same else {}


def _fix_new_pronouns(
    settings: Settings,
    volume_id: int,
    *,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> None:
    """Ask about flagged lines the model has not seen as they are now: what is still flagged after
    a fix was asked once, and a rerun must not pay for it again because another line changed."""
    with open_db(settings.db_path) as conn:
        flagged = _open_pronouns(conn, volume_id)
        asked = _asked_pronouns(conn, volume_id, flagged)
        may_edit = repo.editable(repo.get_translations(conn, list(flagged)))
    new = {
        sid for sid, text in flagged.items() if sid in may_edit and asked.get(sid) != _digest(text)
    }
    if not new:
        return
    answered: set[int] = set()
    try:
        services.fix_pronouns(
            settings, volume_id, only=new, answered=answered, progress=progress, cancel=cancel
        )
    finally:  # a stop, or a scene whose request failed, leaves the others asked
        _record_pronouns(settings, volume_id, not_asked=new - answered)


def _record_pronouns(
    settings: Settings, volume_id: int, *, not_asked: Collection[int] = ()
) -> None:
    with open_db(settings.db_path) as conn, transaction(conn):
        flagged = _open_pronouns(conn, volume_id)
        lines = {sid: _digest(text) for sid, text in flagged.items() if sid not in not_asked}
        if lines != _asked_pronouns(conn, volume_id, flagged):
            repo.add_event(conn, volume_id=volume_id, kind=_FIXED_EVENT, payload={"lines": lines})


def _review(settings: Settings, volume_id: int, **options: Any) -> AuditReport:
    """The AI review as a step: the editing before it was the refine step's work."""
    try:
        return services.auto_review(settings, volume_id, run_editor=False, **options)
    finally:
        # Its corrections change the lines still flagged, or their text. They all had their turn,
        # so the pronoun step of the next run must not take them for new ones.
        _record_pronouns(settings, volume_id)


def _approved(settings: Settings, volume_id: int) -> bool:
    with open_db(settings.db_path) as conn:
        return repo.bible_approved(conn, volume_id)
