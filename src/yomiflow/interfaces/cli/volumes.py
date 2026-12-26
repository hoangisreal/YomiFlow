"""Commands on the library: inspect, import, list, status, reimport, remove, backup, estimate."""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path
from typing import Any

from yomiflow.interfaces.cli.common import _label, _source_lang
from yomiflow.interfaces.cli.output import (
    _not_segmented,
    _result,
    _say_warning,
    about_usd,
    exact_usd,
)
from yomiflow.usecases.config import Settings


def _inspect(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.epub.book import EpubBook
    from yomiflow.content.epub.css import clean_book
    from yomiflow.content.epub.fonts import fix_fonts
    from yomiflow.content.formats import ensure_epub
    from yomiflow.content.segment.structure import coverage_gaps, segment_book
    from yomiflow.usecases.library.importing import book_language

    # Same conversion as import (TXT, DOCX…): inspect must accept what import accepts.
    with tempfile.TemporaryDirectory(prefix="yomiflow-inspect-") as work:
        converted = ensure_epub(args.epub, Path(work), encoding=args.encoding)
        book = EpubBook.open(converted.path)
    report = clean_book(book)
    lang = _source_lang(args) or book_language(book)
    chapters = segment_book(book, cap=settings.session_token_cap, lang=lang)
    gaps = coverage_gaps(book, chapters)
    fonts = fix_fonts(book)
    print(f"{book.title}: {len(chapters)} chapters, source language {lang}")
    print(
        f"span cleanup: inline {report.inline_before} -> {report.inline_after} "
        f"(unwrapped {report.unwrapped}, merged {report.merged}, kept {report.kept_uncertain})"
    )
    print(
        f"fonts removed: {fonts.removed_families or '-'}; "
        f"special: {list(fonts.special_missing) or '-'}"
    )
    total_seg = total_utt = 0
    for i, ch in enumerate(chapters, start=1):
        segs = ch.segments
        utts = sum(len(s.utterances) for s in segs)
        total_seg += len(segs)
        total_utt += utts
        print(
            f"  {i:>3}. {ch.title[:40]:<40} scenes {len(ch.scenes):>3}  segments {len(segs):>4}  "
            f"utterances {utts:>4}  ~{ch.tokens} tok"
        )
    print(f"total: {total_seg} segments, {total_utt} utterances")
    for gap in gaps:
        _say_warning(_not_segmented(gap.doc_path, gap.missing, gap.total), stream=sys.stdout)
    return 0


def _import(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.library.importing import import_epub

    with open_db(settings.db_path) as conn:
        vol = import_epub(
            conn,
            args.epub,
            books_dir=settings.books_dir,
            series=args.series,
            volume=args.volume,
            title=args.title,
            session_cap=settings.session_token_cap,
            force=args.force,
            encoding=args.encoding,
            source_lang=_source_lang(args),
        )
        chapters = repo.list_chapters(conn, vol)
        segs = repo.list_segments(conn, volume_id=vol)
        coverage = repo.latest_event(conn, volume_id=vol, kind="coverage")
        lang = repo.get_volume(conn, vol).source_lang
    print(f"volume {vol}: {len(chapters)} chapters, {len(segs)} segments, source language {lang}")
    gaps = (coverage or {}).get("documents", [])
    for doc in gaps:
        _say_warning(_not_segmented(doc["doc"], doc["missing"], doc["total"]), stream=sys.stdout)
    _result(
        {
            "volume_id": vol,
            "chapters": len(chapters),
            "segments": len(segs),
            "source_lang": lang,
            "coverage_gaps": gaps,
        }
    )
    return 0


def _remove(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases import services

    with open_db(settings.db_path) as conn:  # the number before archiving frees it
        before = repo.get_volume(conn, args.volume_id)
    vol = services.remove_volume(settings, args.volume_id)
    print(
        f"volume {vol.id} ({vol.series_name} T{before.ordinal}) archived; its data is kept "
        f"(`yomiflow restore {vol.id}` brings it back)"
    )
    return 0


def _restore(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    vol = services.restore_volume(settings, args.volume_id)
    print(f"volume {vol.id} restored as {vol.series_name} T{vol.ordinal}")
    _result(vol)
    return 0


def _list(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db

    rows: list[dict[str, Any]] = []
    with open_db(settings.db_path) as conn:
        for v in repo.list_volumes(conn, archived=args.all):
            cost = repo.volume_cost(conn, v.id)
            dry = repo.count_dry_run(conn, v.id)
            state = "archived" if v.archived_at else _state(v.status, dry)
            usd = cost.cost_usd
            spent = "<$0.001" if 0 < usd < 0.001 else f"${usd:.3f}"
            print(f"{v.id:>4}  {_label(v)}  [{state}]  {v.title}  {spent}")
            rows.append({**v.model_dump(mode="json"), "cost_usd": cost.cost_usd, "dry_run": dry})
    _result(rows)
    return 0


def _state(status: str, dry_run: int) -> str:
    """A volume a --dry-run went through is stored as translated, but its lines are English."""
    return "dry run, not translated" if status == "translated" and dry_run else status


def _status(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    s = services.volume_summary(settings, args.volume_id)
    v = s.volume
    print(f"volume {v.id}: {_label(v)} [{_state(v.status, s.dry_run)}] {v.title}")
    print(
        f"translated {s.translated}/{s.segments} segments, {s.open_issues} open QA issues, "
        f"${s.cost.cost_usd:.4f} over {s.cost.calls} calls"
    )
    if s.dry_run:
        print(f"{s.dry_run} segments hold a --dry-run's English echo (not translated)")
    for j in s.jobs:
        print(f"job {j.id} {j.kind} [{j.status}] {j.progress * 100:.0f}% {j.message}")
    dupes = services.duplicate_series(settings)
    for group in dupes:
        names = ", ".join(f"#{r.id} {r.name!r}" for r in group)
        _say_warning(
            f"các bộ {names} chỉ khác nhau ở dạng Unicode (mỗi bộ một sổ tay); hãy nhập lại sách "
            "với `--series` là tên muốn giữ, rồi `remove` tập cũ"
        )
    _result({**s.model_dump(mode="json"), "duplicate_series": dupes})
    return 0


def _backup(args: argparse.Namespace, settings: Settings) -> int:
    from datetime import datetime

    from yomiflow.infra.store.db import backup_db, open_db

    dest = (
        args.output or settings.data_dir / "backups" / f"yomiflow-{datetime.now():%Y%m%d-%H%M%S}.db"
    )
    with open_db(settings.db_path) as conn:
        written = backup_db(conn, dest)
    print(written)
    _result({"path": str(written)})
    return 0


def _usd_guess(v: float | None, money: float | None = None) -> str:
    """``money``: what is left of it without the subscriptions (None: a price is unknown)."""
    if v is not None:
        return about_usd(v)
    if money is None:
        return "no price known"
    return f"{about_usd(money)} and a subscription's quota" if money else "a subscription's quota"


def _estimate_series(name: str, settings: Settings) -> int:
    from yomiflow.usecases import services
    from yomiflow.usecases.estimate import money_left

    s = services.estimate_series(settings, name)
    paid: list[float | None] = []
    for e in s.volumes:
        p1, p2 = money_left(settings, e)
        paid.append(None if p1 is None or p2 is None else p1 + p2)
        cost = None if e.phase1_usd is None or e.phase2_usd is None else e.phase1_usd + e.phase2_usd
        mins = e.phase1_minutes + e.phase2_minutes
        print(f"T{e.ordinal:02d}  {e.title}: {_usd_guess(cost, paid[-1])}, ~{mins:.0f} min")
    local = sorted({c for e in s.volumes for c in e.local})
    known = [p for p in paid if p is not None]
    money = sum(known) if len(known) == len(paid) else None
    print(
        f"series total ({s.series}, {len(s.volumes)} volumes): "
        f"{_usd_guess(s.total_usd, money)}, "
        f"~{s.minutes:.0f} min; spent so far {exact_usd(s.spent_usd)}"
    )
    if local:
        print(f"runs on this machine, free: {', '.join(local)}")
    if quota := sorted({c for e in s.volumes for c in e.quota}):
        print(f"uses a subscription's quota, which no budget counts: {', '.join(quota)}")
    print("a guide from measured ratios, not a quote; cap it with queue --series-budget")
    _result(s)
    return 0


def _estimate(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db
    from yomiflow.usecases.estimate import estimate_volume, money_left

    if args.series is not None:
        return _estimate_series(args.series, settings)
    with open_db(settings.db_path) as conn:
        repo.require_active(conn, args.volume_id)
        e = estimate_volume(conn, settings, args.volume_id)

    money1, money2 = money_left(settings, e)

    print(f"source {e.source_tokens} tokens, {e.untranslated_tokens} still untranslated")
    if e.dry_run:
        print("dry run: the echo provider costs nothing and calls no model")
    else:
        if e.phase1_done and not e.phase1_failed:
            print("Phase 1: done already (rerun prescan only to rebuild the notebook)")
        else:
            again = f", {e.phase1_failed} failed chapters again" if e.phase1_failed else ""
            print(
                f"Phase 1{again} ({settings.prescan_map}, {settings.prescan_reduce}): "
                f"{_usd_guess(e.phase1_usd, money1)}, "
                f"~{e.phase1_minutes:.0f} min"
            )
        print(
            f"Phase 2 ({settings.translate}): {_usd_guess(e.phase2_usd, money2)}, "
            f"~{e.phase2_minutes:.0f} min"
        )
        if e.local:
            print(f"runs on this machine, free: {', '.join(e.local)}")
        if e.quota:
            print(f"uses a subscription's quota, which no budget counts: {', '.join(e.quota)}")
        if e.reasoning:
            print("includes reasoning, a rough part: some models reason far more than others")
        if e.measured_speed:
            print(f"time from the measured speed of {settings.translate} on earlier runs")
        stages = (settings.prescan_map, settings.prescan_reduce, settings.translate)
        deepseek = any(c.provider == "deepseek" for c in stages)
        print(
            "a guide from measured ratios, not a quote"
            + ("; DeepSeek off-peak is 50% less" if deepseek else "")
        )
    if e.unpriced:
        _say_warning(
            f"chưa có bảng giá trước cho {', '.join(e.unpriced)}: app sẽ ghi nhận chi phí nếu "
            "nhà cung cấp trả usage.cost; giới hạn chi tiêu áp dụng ở phía nhà cung cấp AI",
            stream=sys.stdout,
        )
    _result(e)
    return 0


def _reimport(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    r = services.reimport(
        settings,
        args.volume_id,
        args.epub,
        encoding=args.encoding,
        force=args.force,
        source_lang=_source_lang(args),
    )
    print(
        f"volume {r.volume_id} replaces volume {r.archived_volume_id} (archived): "
        f"kept {r.kept} (locked {r.locked_kept}), dropped {r.dropped}, lost {r.lost}, "
        f"untranslated {r.untranslated}"
    )
    if r.locked_tag_mismatch:
        _say_warning(
            f"bản sửa tay không còn khớp thẻ định dạng, đoạn {r.locked_tag_mismatch}",
            stream=sys.stdout,
        )
    for sid in r.locked_moved:
        _say_warning(
            f"bản sửa tay được đặt vào một đoạn lặp lại hoặc đã dời chỗ; hãy xem đoạn {sid}",
            stream=sys.stdout,
        )
    for e in r.locked_lost:
        _say_warning(
            f"bản sửa tay mất đoạn gốc: {e.source[:60]!r} -> {e.text[:60]!r}", stream=sys.stdout
        )
    _result(r)
    return 0
