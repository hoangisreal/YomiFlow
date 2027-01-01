"""Phase 2: translate a volume, and retranslate parts of it."""

from __future__ import annotations

import functools
import logging
import sqlite3
import threading
from collections.abc import Collection
from typing import Literal

from yomiflow.engines.qa.checks import run_qa
from yomiflow.engines.translate.core_v2 import available
from yomiflow.engines.translate.engine import Translator
from yomiflow.engines.translate.state import RouteEntry, RunStats
from yomiflow.infra.llm.base import model_family
from yomiflow.infra.llm.errors import LocalServerDownError, MissingAPIKeyError, ProviderError
from yomiflow.infra.llm.pricing import Budget
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db, transaction
from yomiflow.infra.store.errors import StoreError
from yomiflow.shared.errors import coded
from yomiflow.usecases.config import ModelChoice, Settings, effort_for, spare_effort
from yomiflow.usecases.services.app_settings import review_model
from yomiflow.usecases.services.locks import _locked
from yomiflow.usecases.services.quality import _checked_if_cut_short, qa_chapters
from yomiflow.usecases.services.readiness import can_start
from yomiflow.usecases.services.routes import _live_route, _record_switch
from yomiflow.usecases.services.runners import (
    Progress,
    RetryNotice,
    _free_refused,
    make_runner,
    volume_budget,
)

logger = logging.getLogger(__name__)


@_locked
@_checked_if_cut_short
def fix_pronouns(
    settings: Settings,
    volume_id: int,
    *,
    standalone: bool = False,
    only: Collection[int] | None = None,
    answered: set[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Redo the lines with open pronoun warnings (``only`` these), one targeted request per
    scene. ``answered`` gets the lines the model replied about, also when this ends early."""
    with open_db(settings.db_path) as conn:
        problems: dict[int, list[str]] = {}
        for issue in repo.list_qa_issues(conn, volume_id=volume_id):
            if issue.code != "pronoun" or issue.segment_id is None:
                continue
            if only is None or issue.segment_id in only:
                problems.setdefault(issue.segment_id, []).append(issue.message)
    if not problems:
        return RunStats()
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    try:
        with _live_route(volume_id, eng):
            stats = eng.fix_pronouns(volume_id, problems, standalone=standalone)
    finally:
        if answered is not None:
            answered |= eng.answered
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id, segment_ids=list(problems))
    return stats


MAX_REDO_LINES = 2000
REDO_DEFAULT_REASON = "Người đọc muốn một bản dịch khác cho dòng này."


def redo_segments(
    settings: Settings,
    volume_id: int,
    segment_ids: list[int],
    *,
    issue_code: str | None = None,
    note: str = "",
    preview: list[str] | None = None,
    budget: Budget | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Lock-free core of :func:`retranslate_segments`, shared with the AI review's redo pass.

    The caller must hold the volume lock (``retranslate_segments`` and ``auto_review`` do), and
    passes its own ``budget`` when it goes on spending afterwards.
    """
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        own = {s.id for s in repo.list_segments(conn, volume_id=volume_id)}
        findings: dict[int, list[str]] = {}
        for issue in repo.list_qa_issues(conn, volume_id=volume_id):
            if issue.segment_id is not None:
                findings.setdefault(issue.segment_id, []).append(issue.message)
        wanted = [i for i in segment_ids if i in own]
        missing = len(set(segment_ids) - own)
        if issue_code:
            wanted += [
                i.segment_id
                for i in repo.list_qa_issues(conn, volume_id=volume_id)
                if i.code == issue_code and i.segment_id is not None
            ]
        wanted = list(dict.fromkeys(wanted))  # one line with two issues counts once
        trs = repo.get_translations(conn, wanted)
    problems: dict[int, list[str]] = {}
    skipped = RunStats(skipped_missing=missing)
    for sid in wanted[:MAX_REDO_LINES]:
        tr = trs.get(sid)
        if tr is None or tr.human_locked:
            # Counted, so "0 lines" says why instead of looking like a silent failure.
            if tr is None:
                skipped.skipped_untranslated += 1
            else:
                skipped.skipped_locked += 1
            continue
        if tr.flag == repo.RESTART_FLAG:  # "Continue" translates it; there is no text to redo
            skipped.skipped_untranslated += 1
            continue
        reasons = [note.strip()] if note.strip() else findings.get(sid, [])
        problems[sid] = list(dict.fromkeys(reasons)) or [REDO_DEFAULT_REASON]
    if not problems:
        return skipped
    eng = translator(settings, volume_id, budget=budget, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        if preview is not None:
            return eng.fix_lines(volume_id, problems, mode="redo", preview=preview).model_copy(
                update={"segments_sent": len(problems)}
            )
        stats = eng.fix_lines(volume_id, problems, mode="redo")
    stats = stats.model_copy(
        update={
            "skipped_locked": skipped.skipped_locked,
            "skipped_untranslated": skipped.skipped_untranslated,
            "skipped_missing": skipped.skipped_missing,
            "segments_sent": len(problems),
        }
    )
    with open_db(settings.db_path) as conn:
        run_qa(conn, volume_id, segment_ids=list(problems))
    return stats


@_locked
@_checked_if_cut_short
def retranslate_segments(
    settings: Settings,
    volume_id: int,
    segment_ids: list[int],
    *,
    issue_code: str | None = None,
    note: str = "",
    preview: list[str] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    """Translate chosen lines again inside their replayed scene (job ``segments``, redo-v1).

    The lines are ``segment_ids`` plus every line with an open QA issue ``issue_code``, worked
    out here from the volume's own rows: ids of another volume, untranslated lines and hand
    edits are dropped. Each line is sent with ``note`` or, without one, its open QA findings.
    """
    return redo_segments(
        settings,
        volume_id,
        segment_ids,
        issue_code=issue_code,
        note=note,
        preview=preview,
        progress=progress,
        cancel=cancel,
    )


_skipped_said: set[tuple[str, str]] = set()
_skipped_lock = threading.Lock()


def _say_skipped(msg: str, choice: ModelChoice, exc: Exception, *, chosen: bool) -> None:
    """An optional model left out for a missing key. The built-in default fallback was never
    chosen, so it is only INFO; a model the user picked is a WARNING once per process (every
    translate, fix and retranslate builds a translator)."""
    if chosen:
        with _skipped_lock:
            first = (msg, str(choice)) not in _skipped_said
            _skipped_said.add((msg, str(choice)))
        if first:
            logger.warning(msg, choice, exc)
            return
    logger.info(msg, choice, exc)


def _refusal_fallback(settings: Settings) -> ModelChoice | None:
    """Where a refused scene goes; a model of the same family would refuse it as well."""
    tr, fb = settings.translate, settings.fallback
    if fb is None or model_family(fb.provider, fb.model, settings.providers) == model_family(
        tr.provider, tr.model, settings.providers
    ):
        return None
    return fb


def _line_rescuer(settings: Settings) -> ModelChoice | None:
    """The review model also gets the few lines the whole route failed on."""
    reviewer = review_model(settings)
    dry = settings.translate.provider == repo.DRY_RUN_MODEL
    return None if dry or reviewer.model.endswith(":free") else reviewer


def spare_models(settings: Settings, *, ready_only: bool = True) -> list[ModelChoice]:
    """Models that get lines only when the translate model refuses, fails or runs dry.

    What :func:`translator` hands the engine beside the translate model, so a plan can name them
    before the run. One that cannot start here (no key, not running) is left out there, and here
    unless ``ready_only`` is off: before the secret store is open nobody knows who has a key."""
    if settings.translate.provider == repo.DRY_RUN_MODEL:
        return []  # the echo double refuses nothing
    found = [*settings.translate_chain, _refusal_fallback(settings), _line_rescuer(settings)]
    spares = dict.fromkeys(c for c in found if c is not None and c != settings.translate)
    return [c for c in spares if not ready_only or can_start(settings, c)]


def translator(
    settings: Settings,
    volume_id: int,
    *,
    budget: Budget | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> Translator:
    """``budget``: the running job's own, when this is one of its passes; two of them would let
    each pass spend up to the cap without seeing what the other spent."""
    if budget is None:
        with open_db(settings.db_path) as conn:
            budget = volume_budget(conn, settings, volume_id)
    tr = settings.translate
    for choice in (tr, settings.fallback):
        if choice is not None and choice.model.endswith(":free"):
            # ADR-0008: Phase 2 must not depend on rate-limited free tiers.
            raise _free_refused(ProviderError, choice, "bước dịch")
    notice = RetryNotice(progress)
    fallback = None
    if (fb := _refusal_fallback(settings)) is not None:
        try:
            level = effort_for(settings, "fallback")
            runner = make_runner(
                fb, settings, volume_id, budget, notice, cancel=cancel, thinking=level
            )
            fallback = (runner, fb.model)
        except (MissingAPIKeyError, LocalServerDownError) as exc:
            # The refusal fallback is optional; a missing key must not block the main model.
            _say_skipped(
                'bỏ qua model dự phòng %s: %s (đặt fallback = "none" trong config.toml để tắt hẳn)',
                fb,
                exc,
                chosen=fb != Settings.model_fields["fallback"].default,
            )
    chain: list[RouteEntry] = []
    for choice in settings.translate_chain:
        if choice.model.endswith(":free"):
            raise _free_refused(ProviderError, choice, "bước dịch")
        try:
            level = spare_effort(settings, choice)
            runner = make_runner(
                choice, settings, volume_id, budget, notice, cancel=cancel, thinking=level
            )
        except (MissingAPIKeyError, LocalServerDownError) as exc:
            # Like the refusal fallback: a chain model without a key is left out, not fatal.
            _say_skipped("bỏ qua model %s trong tuyến: %s", choice, exc, chosen=True)
            continue
        family = model_family(choice.provider, choice.model, settings.providers)
        chain.append(RouteEntry(runner, choice.model, family))
    rescuers: list[RouteEntry] = []
    if (reviewer := _line_rescuer(settings)) is not None:
        # Optional: without it, lines the route fails on stay for the reader to see. Its profile
        # may be gone or broken, which only a step that needs it has to report.
        try:
            level = effort_for(settings, "review")
            runner = make_runner(
                reviewer, settings, volume_id, budget, notice, cancel=cancel, thinking=level
            )
            rescuers.append(RouteEntry(runner, reviewer.model))
        except (MissingAPIKeyError, LocalServerDownError, ProviderError) as exc:
            logger.info("model duyệt %s không giúp dịch câu lỗi được: %s", reviewer, exc)
    eng = Translator(
        settings.db_path,
        runner=make_runner(settings.translate, settings, volume_id, budget, notice, cancel=cancel),
        model=settings.translate.model,
        family=model_family(tr.provider, tr.model, settings.providers),
        chain=chain,
        rescuers=rescuers,
        fallback=fallback,
        concurrency=settings.concurrency,
        session_cap=settings.session_token_cap,
        thinking=effort_for(settings, "translate"),
        temperature=settings.temperature,
        max_output_tokens=settings.max_output_tokens,
        offpeak_only=settings.offpeak_only,
        core_v2=settings.core_v2,
        dynamic_bible=settings.dynamic_bible,
        compact_tags=settings.compact_tags,
        progress=notice.report if progress is not None else None,
        cancel=cancel,
    )
    eng.on_switch = functools.partial(_record_switch, settings.db_path, volume_id)
    eng.retry_notice = notice
    return eng


# A run goes on with this many lines still in the original: it lists them for the reader. More is
# no longer a book with a few holes, so editing it would be paid for too early.
MISSING_LINES_MIN = 5
MISSING_LINES_SHARE = 0.02


def too_many_failed(settings: Settings, volume_id: int, failed: int) -> bool:
    """Whether ``failed`` lines are too many for the steps after translating to go on."""
    if failed <= MISSING_LINES_MIN:
        return False
    with open_db(settings.db_path) as conn:
        return failed > missing_allowed(repo.volume_progress(conn, volume_id)[0])


def missing_allowed(total: int) -> int:
    """How many of a volume's ``total`` lines a run may leave in the original."""
    return max(MISSING_LINES_MIN, int(total * MISSING_LINES_SHARE))


@_locked
@_checked_if_cut_short
def translate(
    settings: Settings,
    volume_id: int,
    *,
    chapter_ids: list[int] | None = None,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    if settings.core_v2 and not available():
        raise coded(ValueError("Thiếu mô-đun Rust cho Core v2."), "core_v2_unavailable")
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.translate_volume(volume_id, chapter_ids=chapter_ids)
    with open_db(settings.db_path) as conn:
        qa_chapters(conn, volume_id, chapter_ids)
    return stats


# What a volume started over keeps of the notebook: all of it, or (``reread``) only what the
# reader wrote or confirmed, with the book read ahead again.
StartOver = Literal["keep", "reread"]


def _start_over_asked(
    conn: sqlite3.Connection,
    settings: Settings,
    volume_id: int,
    how: StartOver,
    chapter_ids: list[int] | None,
) -> dict[str, object]:
    """What makes two requests the same one. Chapters by number (None: all of them), as a
    reimport gives new ids and may find another count."""
    chosen = (
        None
        if chapter_ids is None
        else [c.ordinal for c in repo.list_chapters(conn, volume_id) if c.id in chapter_ids]
    )
    return {"notebook": how, "model": str(settings.translate), "chapters": chosen}


def unfinished_start_over(
    settings: Settings,
    volume_id: int,
    how: StartOver = "keep",
    *,
    chapter_ids: list[int] | None = None,
) -> int | None:
    """Lines left of the same request made earlier, or None when it has to be made (again).

    A command that is run a second time goes on instead of marking everything once more: that
    would pay again for the lines it already translated. Lines that never had a translation
    count too: the same command asked for them."""
    with open_db(settings.db_path) as conn:
        last = repo.open_start_over(conn, volume_id)
        if last is None:
            return None
        asked = _start_over_asked(conn, settings, volume_id, how, chapter_ids)
        ids = [
            s.id
            for s in repo.list_segments(conn, volume_id=volume_id)
            if chapter_ids is None or s.chapter_id in chapter_ids
        ]
        left = len(ids) - len(repo.settled(repo.get_translations(conn, ids)))
        reading = how == "reread" and not repo.phase1_done(conn, volume_id)
    if any(last.payload.get(k) != v for k, v in asked.items()) or not (left or reading):
        return None
    return left


@_locked
def start_over(
    settings: Settings,
    volume_id: int,
    how: StartOver = "keep",
    *,
    chapter_ids: list[int] | None = None,
) -> int:
    """Mark every machine line to be translated again; how many. Calls no model.

    The next run does the work and any later one carries it on, so stopping halfway pays for
    nothing twice. The old text stays in the book until its replacement is there, and hand edits
    stay for good.
    """
    if settings.translate.provider == repo.DRY_RUN_MODEL:
        raise coded(
            StoreError(
                "chạy thử (echo) không thay được bản dịch thật; chọn một model rồi dịch lại"
            ),
            "start_over_dry_run",
        )
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, volume_id)
        with transaction(conn):
            lines = repo.flag_restart(
                conn,
                segment_ids=[
                    s.id
                    for s in repo.list_segments(conn, volume_id=volume_id)
                    if chapter_ids is None or s.chapter_id in chapter_ids
                ],
            )
            if lines:
                repo.set_volume_status(conn, volume_id, "translating")
            if how == "reread":
                repo.clear_prescan(conn, volume_id=volume_id)
                repo.add_event(conn, volume_id=volume_id, kind=repo.PRESCAN_RESTART, payload={})
            asked = _start_over_asked(conn, settings, volume_id, how, chapter_ids)
            repo.add_event(
                conn,
                volume_id=volume_id,
                kind=repo.START_OVER_EVENT,
                payload={"lines": lines, **asked},
            )
    logger.info("tập %d: dịch lại từ đầu %d đoạn (sổ tay: %s)", volume_id, lines, how)
    return lines


def retranslate_scene(
    settings: Settings,
    scene_id: int,
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    with open_db(settings.db_path) as conn:
        chapter = repo.get_chapter(conn, repo.get_scene(conn, scene_id).chapter_id)
    return _retranslate_scene(settings, chapter.volume_id, scene_id, progress, cancel)


@_locked
@_checked_if_cut_short
def _retranslate_scene(
    settings: Settings,
    volume_id: int,
    scene_id: int,
    progress: Progress | None,
    cancel: threading.Event | None,
) -> RunStats:
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.retranslate_scene(scene_id)
    with open_db(settings.db_path) as conn:
        seg_ids = [s.id for s in repo.list_segments(conn, scene_id=scene_id)]
        run_qa(conn, volume_id, segment_ids=seg_ids)
    return stats


@_locked
@_checked_if_cut_short
def retranslate_for_bible(
    settings: Settings,
    volume_id: int,
    character_ids: set[str],
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> RunStats:
    with open_db(settings.db_path) as conn:
        upto = repo.last_event_id(conn)  # before the notebook is read: later edits stay pending
    eng = translator(settings, volume_id, progress=progress, cancel=cancel)
    with _live_route(volume_id, eng):
        stats = eng.retranslate_for_bible(volume_id, character_ids)
    with open_db(settings.db_path) as conn:
        # Lines that failed are flagged "stale" and offered by QA. An echo never replaces real
        # text, so a --dry-run over a translated volume has redone nothing.
        dry = eng.runner.provider.name == repo.DRY_RUN_MODEL
        if not (dry and repo.has_machine_text(conn, volume_id)):
            repo.close_bible_changes(conn, volume_id, character_ids, upto=upto)
        run_qa(conn, volume_id)
    return stats
