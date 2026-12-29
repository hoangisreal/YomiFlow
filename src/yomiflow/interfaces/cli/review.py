"""Commands after the translation: QA, refine, AI review, replacement rules."""

from __future__ import annotations

import argparse
from typing import Literal

from yomiflow.interfaces.cli.common import _chapter_ids, _stats_code
from yomiflow.interfaces.cli.output import (
    _OUT,
    ExitCode,
    _progress,
    _result,
    _say_error,
    _say_warning,
)
from yomiflow.usecases.config import Settings


def _rules(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.engines.translate.rules import RuleError
    from yomiflow.usecases import services

    try:
        if args.rules_cmd == "add":
            body = services.RuleInput(
                pattern=args.pattern,
                replacement=args.replacement,
                is_regex=args.regex,
                case_sensitive=args.case_sensitive,
                note=args.note,
            )
            scope: Literal["global", "series"] = "global" if args.global_rule else "series"
            rule = services.add_rule(settings, args.volume_id, body, scope=scope)
            print(f"rule {rule.id} added ({scope})")
            _result(rule)
            return 0
    except RuleError as exc:
        _say_error(f"quy tắc không hợp lệ: {exc}")
        _OUT.fail("RuleError", str(exc))
        return ExitCode.USAGE
    if args.rules_cmd == "rm":
        services.delete_rule(settings, args.rule_id)
        print(f"rule {args.rule_id} deleted")
        _result({"deleted": args.rule_id})
        return 0
    if args.rules_cmd in ("apply", "preview"):
        write = args.rules_cmd == "apply" and args.write
        if not write:
            print("preview only, nothing is changed (`rules <id> apply --write` changes the text)")
        applied = services.apply_rules(settings, args.volume_id, write=write)
        for c in applied.changes:
            print(f"#{c.segment_id}: {c.before}\n   → {c.after}")
        verb = "changed" if applied.written else "would change (preview; --write to apply)"
        print(f"{len(applied.changes)} lines {verb}")
        _result(applied)
        return 0
    if args.rules_cmd == "suggest":
        found = services.rule_suggestions(settings, args.volume_id, min_count=args.min_count)
        for sg in found.suggestions:
            also = f", would also change {sg.also_changes} lines" if sg.also_changes else ""
            term = f", notebook: {sg.source_term!r}" if sg.source_term else ""
            print(f"{sg.count:>4} lines: {sg.old!r} → {sg.new!r}{also}{term}")
            for ex in sg.examples:
                print(f"      #{ex.segment_id}: {ex.before}\n        → {ex.after}")
        if not found.suggestions:
            print(f"no suggestions ({found.edited_lines} hand-edited lines compared)")
        _result(found)
        return 0
    view = services.list_rules(settings, args.volume_id)
    for r in view.rules:
        scope = "global" if r.series_id is None else "series"
        flags = "".join(
            f for f, on in (("R", r.is_regex), ("C", r.case_sensitive), ("-", not r.enabled)) if on
        )
        print(f"{r.id:>4} {scope:<6} {flags:<3} {r.pattern!r} → {r.replacement!r}")
        if r.enabled and r.problem is not None:
            print(f"     does not run: {r.problem.detail}")
    if not view.rules:
        print("no rules")
    _result(view)
    return 0


def _qa(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    issues = services.qa(settings, args.volume_id)
    for i in issues:
        loc = f"seg {i.segment_id}" if i.segment_id is not None else "vol"
        print(f"[{i.severity}] {loc} {i.code}: {i.message}")
    print(f"{len(issues)} issues")
    _result(issues)
    return 0


def _review(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    report = services.auto_review(
        settings,
        args.volume_id,
        run_editor=not args.no_editor,
        resolve_issues=not args.no_resolve,
        check_consistency=True,
        score_audit=not args.no_audit,
        max_rounds=max(1, args.max_rounds),
        depth=args.read,
        model=settings.translate if args.model else None,
        progress=_progress,
    )
    print(report.model_dump_json(indent=2))
    _result(report)
    unread = report.read.lines_total - report.read.lines_read if report.read is not None else 0
    if args.dry_run or not (report.chapters_unscored or unread):
        return ExitCode.OK  # the offline echo model never scores or reads anything
    kind, missed = (
        ("LinesUnread", f"{unread} dòng chưa đọc soát được")
        if unread
        else ("ChaptersUnscored", f"{report.chapters_unscored} chương chưa chấm được")
    )
    message = f"{missed}; chạy lại đúng lệnh này để thử lại"
    _say_warning(message)
    _OUT.fail(kind, message)
    return ExitCode.ERROR


def _replace(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    query = services.ReplaceQuery(
        find=args.find,
        replace=args.replacement,
        scope="series" if args.series else "volume",
        ignore_case=args.ignore_case,
        whole_word=args.whole_word,
    )
    preview = services.find_replace(settings, args.volume_id, query)
    for m in preview.matches:
        bad = f"  ✗ {m.error}" if m.error else ""
        print(f"#{m.segment_id}: {m.before}\n   → {m.after}{bad}")
    if args.apply:
        ids = [m.segment_id for m in preview.matches if m.error is None]
        shown = {m.segment_id: m.before for m in preview.matches}
        done = services.apply_replace(
            settings, args.volume_id, query, ids, lock=args.lock, before=shown
        )
        how = " (locked as hand edits)" if args.lock else ""
        print(f"{done.applied} replaced{how}, {done.skipped} skipped")
        _result(done)
        return 0
    more = " (truncated)" if preview.truncated else ""
    print(f"{len(preview.matches)} matches{more}; --apply to write")
    _result(preview)
    return 0


def _refine(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases import services

    chapter_ids = _chapter_ids(settings, args.volume_id, args.chapters)
    if chapter_ids == []:
        return ExitCode.USAGE
    # --model given on the CLI wins; otherwise services.refine picks the model for the mode.
    override = settings.translate if args.model else None
    stats = services.refine(
        settings,
        args.volume_id,
        chapter_ids=chapter_ids,
        model=override,
        force=args.force,
        mode=args.mode,
        policy=getattr(args, "policy", None),
        progress=_progress,
    )
    print(
        f"refine: {stats.edits_accepted} edits accepted, {stats.edits_rejected} refused by the "
        f"checks (draft kept), {stats.scenes_reused} scenes already refined, "
        f"{stats.segments_locked} hand edits left alone"
    )
    with open_db(settings.db_path) as conn:
        cost = repo.volume_cost(conn, args.volume_id)
    print(
        f"cost so far: ${cost.cost_usd:.4f} ({cost.calls} calls, "
        f"cache hit {cost.cache_hit_tokens} tok)"
    )
    _result({"stats": stats, "volume_cost": cost})
    return _stats_code(stats)
