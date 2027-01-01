"""Commands that translate: run, queue, translate, and retranslating parts."""

from __future__ import annotations

import argparse

from yomiflow.infra.llm.keys import redact
from yomiflow.interfaces.cli.common import _chapter_ids, _source_lang, _stats_code
from yomiflow.interfaces.cli.exports import _warn_export
from yomiflow.interfaces.cli.output import (
    _OUT,
    ExitCode,
    _progress,
    _result,
    _say_error,
    _say_warning,
    exit_code_for,
)
from yomiflow.interfaces.cli.spending import _confirm_spend, _not_confirmed
from yomiflow.usecases.config import Settings


def _queue(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    result = services.run_queue(
        settings,
        args.series,
        auto_approve=args.auto_approve,
        progress=_progress,
        series_budget_usd=args.series_budget,
    )
    print(f"\ntranslated volumes: {result.translated or 'none this run'}")
    if result.missing:
        print(f"{result.missing} lines could not be translated and stay in the original")
    result.error = redact(result.error)
    _result(result)
    if result.failed is not None:
        _say_error(f"dừng ở tập {result.failed}: {result.error}")
        kind = type(result.cause).__name__ if result.cause else "VolumeFailed"
        _OUT.fail(kind, f"tập {result.failed}: {result.error}")
        # Budget, quota and key problems keep their own codes: they need the user.
        return exit_code_for(result.cause) if result.cause else ExitCode.ERROR
    if result.waiting_for is not None:
        print(
            f"đang chờ duyệt sổ tay của tập {result.waiting_for}: xem lại (app hoặc "
            f"`bible {result.waiting_for}`), rồi `approve {result.waiting_for}` và chạy lại queue"
        )
        _OUT.fail("NeedsReview", f"sổ tay của tập {result.waiting_for} cần được duyệt")
        return ExitCode.NEEDS_REVIEW
    return 0


def _bible_retranslate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.io import load_bible
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases import services

    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, args.volume_id).series_id)
    found = {
        ref: bible.by_id(ref) or bible.by_name(ref) or bible.character(ref)
        for ref in args.characters
    }
    if unknown := [ref for ref, c in found.items() if c is None]:
        # A typo must not report a successful run of nothing.
        known = ", ".join(c.id for c in bible.characters) or "chưa có ai"
        message = f"sổ tay không có nhân vật {', '.join(unknown)} (đang có: {known})"
        _say_error(message)
        _OUT.fail("UsageError", message)
        return ExitCode.USAGE
    ids = {c.id for c in found.values() if c is not None}
    stats = services.retranslate_for_bible(settings, args.volume_id, ids, progress=_progress)
    print(f"retranslated {stats.scenes} scenes, {stats.segments_failed} segments failed")
    _result({"stats": stats})
    return _stats_code(stats)


def _translate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases import services

    chapter_ids = _chapter_ids(settings, args.volume_id, args.chapters)
    if chapter_ids == []:  # a typo must not report a successful run of nothing
        return ExitCode.USAGE
    vid = args.volume_id
    if args.core_v2:
        from yomiflow.engines.translate.core_v2 import native

        try:
            _ = native().batches
        except ImportError, AttributeError:
            message = "--core-v2 cần bản yf_context mới trên PYTHONPATH (xem docs/BENCHMARK.md)"
            _say_error(message)
            _OUT.fail("UsageError", message)
            return ExitCode.USAGE
    if args.start_over:
        how = args.start_over
        left = (
            None
            if args.fresh
            else services.unfinished_start_over(settings, vid, how, chapter_ids=chapter_ids)
        )
        if left is None:
            lines = services.start_over(settings, vid, how, chapter_ids=chapter_ids)
            print(f"{lines} segments to translate again; hand edits kept")
        else:
            print(
                f"going on with the earlier start-over: {left} segments left "
                "(--fresh translates every line again)"
            )
        if how == "reread":
            with open_db(settings.db_path) as conn:
                read = repo.phase1_done(conn, vid)
            if not read or services.prescan_map_failures(settings, vid):
                services.prescan(settings, vid, progress=_progress)
            if failed := services.prescan_map_failures(settings, vid):
                # A notebook that misses chapters would be paid for with every line after it.
                message = f"đọc trước lỗi ở chương {failed}; chạy lại đúng lệnh này để thử lại"
                _say_warning(message)
                _OUT.fail("MapFailed", message)
                return ExitCode.ERROR
    with open_db(settings.db_path) as conn:
        # README's order is prescan → approve → translate; skipping it is allowed, not silent.
        dry = settings.prescan_map.provider == repo.DRY_RUN_MODEL
        if repo.prescan_done(conn, vid, dry_run=dry) is None:
            print(
                "note: no notebook yet, so names and forms of address are guessed scene by "
                f"scene; run `yomiflow prescan {vid}` (then `yomiflow approve {vid}`) first"
            )
        elif not repo.bible_approved(conn, vid):
            print(
                f"note: the notebook is not reviewed yet; check it (`yomiflow bible {vid}`) "
                f"and run `yomiflow approve {vid}`"
            )
    overrides: dict[str, object] = {}
    if args.core_v2:
        overrides["core_v2"] = True
    if getattr(args, "dynamic_bible", False):
        overrides["dynamic_bible"] = True
    if getattr(args, "compact_tags", False):
        overrides["compact_tags"] = True
    effective = settings.model_copy(update=overrides) if overrides else settings
    stats = services.translate(
        effective, args.volume_id, chapter_ids=chapter_ids, progress=_progress
    )
    # One line like `run`; the full counters are in --json.
    print(
        f"translated {stats.segments_written} segments ({stats.segments_cached} from cache, "
        f"{stats.scenes_reused} scenes already done, {stats.segments_locked} hand edits kept), "
        f"{stats.segments_failed} failed"
    )
    with open_db(settings.db_path) as conn:
        cost = repo.volume_cost(conn, args.volume_id)
    print(
        f"cost so far: ${cost.cost_usd:.4f} "
        f"({cost.calls} calls, cache hit {cost.cache_hit_tokens} tok)"
    )
    _result({"stats": stats, "volume_cost": cost})
    return _stats_code(stats)


def _retranslate_scene(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    stats = services.retranslate_scene(settings, args.scene_id, progress=_progress)
    print(f"retranslated {stats.segments_written} segments, {stats.segments_failed} failed")
    _result({"stats": stats})
    return _stats_code(stats)


def _fix_pronouns(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    stats = services.fix_pronouns(
        settings,
        args.volume_id,
        standalone=bool(getattr(args, "standalone", False)),
        progress=_progress,
    )
    print(f"fixed {stats.segments_written} segments")
    _result({"stats": stats})
    return _stats_code(stats)


def _retranslate_lines(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    if not args.segment_ids and not args.issue:
        _say_error("hãy đưa id các đoạn và/hoặc --issue MÃ")
        _OUT.fail("UsageError", "chưa chọn dòng nào")
        return ExitCode.USAGE
    stats = services.retranslate_segments(
        settings,
        args.volume_id,
        args.segment_ids,
        issue_code=args.issue,
        note=args.note,
        progress=_progress,
    )
    skipped = [
        f"{n} {why}"
        for n, why in (
            (stats.skipped_locked, "hand-edited (unlock them first)"),
            (stats.skipped_untranslated, "untranslated (use translate)"),
            (stats.skipped_missing, f"not in volume {args.volume_id}"),
        )
        if n
    ]
    print(
        f"retranslated {stats.segments_written} lines, {stats.segments_failed} failed"
        + (f"; skipped {', '.join(skipped)}" if skipped else "")
    )
    _result({"stats": stats})
    return _stats_code(stats)


def _run(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.infra.store.errors import AlreadyImportedError
    from yomiflow.usecases import services
    from yomiflow.usecases.library.importing import import_epub

    resumed = False
    with open_db(settings.db_path) as conn:
        try:
            vol = import_epub(
                conn,
                args.epub,
                books_dir=settings.books_dir,
                series=args.series,
                volume=args.volume,
                session_cap=settings.session_token_cap,
                encoding=args.encoding,
                source_lang=_source_lang(args),
            )
        except AlreadyImportedError as exc:
            # Rerunning the same command is how an interrupted run resumes (Ctrl-C says so):
            # the earlier volume keeps its checkpoints, so continue it rather than refuse.
            vol, resumed = exc.volume_id, True
            have = repo.get_volume(conn, vol).source_lang
            want = _source_lang(args)
            if want is not None and want != have:
                # The volume is segmented for its own language: resuming it would translate
                # with the other one in mind (ADR-0018). Changing it is a reimport.
                from yomiflow.shared.errors import coded

                raise coded(
                    ValueError(
                        f"tập {vol} đã được nhập với ngôn ngữ gốc {have}; muốn đổi sang {want}, "
                        f"chạy: yomiflow reimport {vol} --source-lang {want}"
                    ),
                    "source_lang_mismatch",
                    volume=vol,
                    have=have,
                    want=want,
                ) from None
        dry = settings.prescan_map.provider == repo.DRY_RUN_MODEL
        prescanned = repo.prescan_done(conn, vol, dry_run=dry) is not None
    print(f"resuming volume {vol}" if resumed else f"imported volume {vol}")
    args.volume_id = vol
    if not _confirm_spend(args, settings):
        return _not_confirmed(
            f"đã hủy, chưa gọi model nào; tập {vol} vẫn ở trong thư viện, chạy lại đúng lệnh này "
            "để dịch"
        )
    # A finished Phase 1 is not redone (the reduce call would be paid again and could undo a
    # reviewed bible); one with failed chapters reruns, and prescan retries only those.
    if not prescanned or services.prescan_map_failures(settings, vol):
        services.prescan(settings, vol, progress=_progress)
    if failed := services.prescan_map_failures(settings, vol):
        # A partial bible would translate names and pronouns wrong (as the desktop pipeline).
        message = f"đọc trước lỗi ở chương {failed}; chạy lại đúng lệnh này để thử lại"
        _say_warning(message)
        _result(
            {
                "volume_id": vol,
                "resumed": resumed,
                "map_failed_chapters": failed,
                "stats": None,
                "export": None,
            }
        )
        _OUT.fail("MapFailed", message)
        return ExitCode.ERROR
    stats = services.translate(settings, vol, progress=_progress)
    report = services.export(settings, vol, args.output)
    done = stats.segments_written + stats.segments_cached
    # The echo double copies the English source: never call that "translated".
    verb = (
        "dry run: {} segments echoed in English (not translated)"
        if settings.translate.provider == repo.DRY_RUN_MODEL
        else "translated {} segments"
    )
    print(f"{verb.format(done)}, failed {stats.segments_failed}; wrote {report.output}")
    _warn_export(report)
    _result(
        {
            "volume_id": vol,
            "resumed": resumed,
            "map_failed_chapters": [],
            "stats": stats,
            "export": report,
        }
    )
    return _stats_code(stats)
