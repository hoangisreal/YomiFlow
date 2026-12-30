"""Commands on the series notebook: prescan, bible, approve, forms of address, style, reference."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Literal

from yomiflow.interfaces.cli.common import _hint_bible_retranslate
from yomiflow.interfaces.cli.output import (
    _OUT,
    ExitCode,
    _progress,
    _result,
    _say_error,
    _say_warning,
    about_usd,
)
from yomiflow.usecases.config import Settings


def _prescan(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    bible = services.prescan(
        settings,
        args.volume_id,
        compact_reduce=bool(getattr(args, "compact_reduce", False)),
        progress=_progress,
    )
    print(
        f"bible: {len(bible.characters)} characters, {len(bible.edges)} edges, "
        f"{len(bible.glossary)} terms, {len(bible.proposals)} proposals"
    )
    failed = services.prescan_map_failures(settings, args.volume_id)
    _result(
        {
            "characters": len(bible.characters),
            "edges": len(bible.edges),
            "terms": len(bible.glossary),
            "proposals": len(bible.proposals),
            "map_failed_chapters": failed,
        }
    )
    if failed:
        _say_warning(
            f"đọc trước lỗi ở chương {failed}; chạy lại prescan để thử lại các chương đó",
            stream=sys.stdout,
        )
        _OUT.fail("MapFailed", f"đọc trước lỗi ở chương {failed}; chạy lại prescan")
        return 1
    return 0


def _bible(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.io import load_bible
    from yomiflow.infra.store import repo
    from yomiflow.infra.store.db import open_db

    if args.review:
        from yomiflow.usecases import services

        review = services.address_review(settings, args.volume_id)
        _result(review)
        if args.output is not None:
            args.output.write_text(review.model_dump_json(indent=2), encoding="utf-8")
            print(f"review written to {args.output}")
            return 0
        for r in review.rows:
            mark = "!" if r.needs_review else "📌" if r.status == "pinned" else " "
            since = f" (từ ch {r.chapter})" if r.chapter else ""
            print(
                f"{mark} {r.src_name} → {r.dst_name}{since}: {r.self_term}/{r.other_term}"
                f" · {r.relation_label or '—'} · {r.source} · {r.lines} lượt"
            )
            if (s := r.suggestion) is not None:
                print(
                    f"    bản dịch cố ý dùng {s.self_term}/{s.other_term} ở {s.lines}/{s.total} "
                    "đoạn; nhận hay giữ cặp cũ: trang Sổ tay"
                )
        print("sửa quan hệ: trang bible (web) hoặc PUT /api/v1/volumes/<id>/bible/address")
        return 0
    if args.share:
        from yomiflow.usecases import services

        _name, shared = services.share_notebook(settings, args.volume_id)
        _result(json.loads(shared))
        if args.output is not None:
            args.output.write_text(shared, encoding="utf-8")
            print(f"notebook to share written to {args.output}")
        else:
            print(shared)
        return 0
    with open_db(settings.db_path) as conn:
        bible = load_bible(conn, repo.get_volume(conn, args.volume_id).series_id)
    # The revision lets bible-import refuse the file if the bible changes before it comes back.
    dumped = json.loads(bible.model_dump_json())
    text = json.dumps({"revision": bible.digest(), **dumped}, ensure_ascii=False, indent=2)
    _result(bible)
    if args.output is not None:
        args.output.write_text(text, encoding="utf-8")
        print(f"bible written to {args.output}")
    else:
        print(text)
    return 0


def _bible_merge(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.share import MAX_CHARS, ShareError
    from yomiflow.usecases import services

    try:
        if args.file.stat().st_size > 4 * MAX_CHARS:  # bytes of UTF-8: not even read
            raise ShareError("tệp sổ tay quá lớn")
        seen, saved = services.merge_shared(
            settings, args.volume_id, args.file.read_text(encoding="utf-8-sig")
        )
    except (OSError, UnicodeDecodeError, ShareError) as exc:
        why = f"{args.file}: {exc}"
        _say_error(why)
        _OUT.fail("BadBible", why)
        return 1
    if seen.series:
        print(f"tệp của bộ “{seen.series}”")
    counts = {state: 0 for state in ("new", "adds", "differs", "unusable")}
    for e in seen.diff.entries:
        if e.kind == "style":
            print("  để lại ghi chú văn phong của tệp; muốn dùng thì xem ở trang Sổ tay")
            continue
        counts[e.state] += 1
        if e.state in ("differs", "unusable"):
            said = ", ".join(f"{f.mine or '—'} ≠ {f.theirs}" for f in e.fields)
            print(f"  giữ của bạn: {e.label} ({said})" if e.changes else f"  bỏ qua: {e.label}")
    print(
        f"thêm {counts['new']} mục, bổ sung {counts['adds']} mục, giữ {counts['differs']} mục "
        f"khác, bỏ qua {counts['unusable']} mục; {seen.diff.same} mục đã có"
    )
    changed = saved.changed_characters if saved else []
    _hint_bible_retranslate(args.volume_id, changed)
    _result({**counts, "same": seen.diff.same, "changed_characters": changed})
    return 0


ID_SHOWN = 8  # characters of a proposal's id: enough, only one waits at a time


def _usage(why: str) -> int:
    _say_error(why)
    _OUT.fail("UsageError", why)
    return ExitCode.USAGE


def _bible_suggest(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    named: str | None = args.proposal
    if args.request is not None and named is not None:
        return _usage("--proposal là để lưu đề xuất đã có, không dùng chung với lời dặn mới")
    if args.request is None and args.apply and named is None:
        return _usage(
            "xem đề xuất và mã của nó trước (cùng lệnh này, không có --apply), rồi thêm --proposal"
        )
    if args.request is None:
        seen = services.proposal_view(settings, args.volume_id)
    else:
        seen = services.suggest_changes(settings, args.volume_id, args.request, progress=_progress)
    if seen.proposal is None:
        why = "chưa có đề xuất nào cho tập này: thêm lời dặn để hỏi AI"
        _say_error(why)
        _OUT.fail("NoProposal", why)
        return ExitCode.ERROR
    if named is not None and (len(named) < ID_SHOWN or not seen.proposal.id.startswith(named)):
        why = f"đề xuất {named!r} không còn: đã có câu trả lời khác từ lúc đó"
        _say_error(why)
        _OUT.fail("ProposalGone", why)
        return ExitCode.ERROR
    if seen.proposal.answer:
        print(seen.proposal.answer)
    entries = seen.proposal.entries
    signs = {"new": "+", "differs": "~", "deleted": "-", "unusable": "!"}
    for e in entries:
        said = ", ".join(f"{f.name}: {f.mine or '—'} → {f.theirs or '—'}" for f in e.fields)
        print(f"  {signs[e.state]} {e.kind} {e.label}: {said or e.code}")
    if seen.proposal.malformed:
        print(f"  bỏ {seen.proposal.malformed} mục model viết sai dạng")
    # Nobody has read the list yet: what would go is left for the reader to tick in the app.
    deletions = sum(e.state == "deleted" for e in entries)
    changes = [change for e in entries if e.state != "deleted" for change in e.changes]
    saved = None
    sample = seen.proposal.dry_run
    if args.apply and changes and not sample and not args.dry_run:
        # Only on the notebook the model was shown: nobody sees here what an edit made since loses.
        asked_of = seen.proposal.revision
        try:
            saved = services.change_notebook(settings, args.volume_id, changes, revision=asked_of)
        except services.BibleConflictError:
            why = (
                "sổ tay hoặc số tập đã đổi từ lúc hỏi AI nên chưa lưu gì; đề xuất vẫn còn: chọn "
                "từng mục ở "
                "trang Sổ tay, thẻ “Nhờ AI”"
            )
            _say_error(why)
            _OUT.fail("BibleConflictError", why)
            return ExitCode.ERROR
        _hint_bible_retranslate(args.volume_id, saved.changed_characters)
    elif sample:
        print("đây là câu trả lời mẫu, không lưu vào sổ tay")
    elif changes:
        print(
            "chưa lưu gì: chọn từng mục ở trang Sổ tay, hoặc lưu đúng các mục này, không hỏi AI "
            f"lại: yomiflow bible-suggest {args.volume_id} --apply "
            f"--proposal {seen.proposal.id[:ID_SHOWN]}"
        )
    if args.apply and deletions:
        print(f"không tự xóa {deletions} mục: mở trang Sổ tay, thẻ “Nhờ AI”, để chọn")
    _result(
        {
            **seen.proposal.model_dump(mode="json"),
            "saved": saved is not None,
            "changed_characters": saved.changed_characters if saved else [],
        }
    )
    return 0


def _bible_import(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.model import Bible
    from yomiflow.usecases import services

    if args.merge:
        return _bible_merge(args, settings)
    try:
        raw = json.loads(args.file.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict) and "yomiflow_notebook" in raw:
            # Read as a whole notebook it is an empty one, and would replace everything.
            raise ValueError("đây là sổ tay được chia sẻ, hãy thêm --merge")
        new = Bible.model_validate(raw)
    except (OSError, ValueError) as exc:  # JSONDecodeError and ValidationError included
        why = f"{args.file} không phải sổ tay hợp lệ: {str(exc).splitlines()[0]}"
        _say_error(why)
        _OUT.fail("BadBible", why)
        return 1
    # `bible -o` writes the revision it exported; a hand-made file has none and replaces.
    revision = raw.get("revision") if isinstance(raw, dict) else None
    if args.force or not isinstance(revision, str):
        revision = None
    # Through the same checks as the app's save (duplicate ids/codes, dangling edges → USAGE).
    try:
        saved = services.replace_bible(settings, args.volume_id, new, revision=revision)
    except services.BibleConflictError:
        why = (
            "sổ tay đã đổi sau khi tệp này được xuất (đọc trước chạy lại hoặc sửa trong app); "
            "hãy xuất lại rồi sửa lại, hoặc thêm --force để vẫn thay thế"
        )
        _say_error(why)
        _OUT.fail("BibleConflictError", why)
        return ExitCode.ERROR
    print(
        f"imported: {len(new.characters)} characters, {len(new.edges)} edges; "
        f"{len(saved.changed_characters)} changed"
    )
    _hint_bible_retranslate(args.volume_id, saved.changed_characters)
    _result(saved)
    return 0


def _approve(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    done = services.approve_bible(settings, args.volume_id)
    print("bible approved" if done else "bible was already approved")
    _result({"approved": True, "already_approved": not done})
    return 0


def _translator_notes(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    if args.state is not None:
        services.set_translator_notes(settings, args.volume_id, args.state == "on", revision=None)
    enabled = services.bible_view(settings, args.volume_id).bible.translator_notes
    count = services.count_translator_notes(settings, args.volume_id)
    state = "bật" if enabled else "tắt"
    print(f"chú thích của người dịch: {state}; {count} đoạn của tập này có chú thích")
    if args.state == "on":
        print(
            "chỉ các đoạn dịch từ giờ mới có chú thích; muốn có ở chương đã dịch thì dịch lại cảnh"
        )
    _result({"translator_notes": enabled, "notes": count})
    return 0


def _address_style(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    if args.style is None:
        style = services.bible_view(settings, args.volume_id).bible.address_style
        print(f"address style: {style} (change: address-style {args.volume_id} modern|classic)")
        _result({"address_style": style})
        return 0
    saved = services.set_address_style(settings, args.volume_id, args.style, revision=None)
    print(f"address style: {saved.address_style}; {saved.changed_edges} pairs changed")
    _hint_bible_retranslate(args.volume_id, saved.changed_characters)
    _result(saved)
    return 0


def _notebook(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.termsets import TermsetError
    from yomiflow.usecases import services

    cmd = args.notebook_cmd
    try:
        if cmd == "termsets":
            sets = services.list_termsets(settings)
            for t in sets:
                print(f"{t.name}: {t.entries if t.entries >= 0 else 'unreadable'}")
            if not sets:
                print(f"no term sets in {settings.data_dir / 'termsets'}")
            _result(sets)
            return 0
        if cmd == "import":
            imported = services.import_termset(settings, args.volume_id, args.name)
            print(f"{len(imported.added)} added, {len(imported.skipped)} already in the notebook")
            _result(imported)
            return 0
        if cmd == "export":
            saved = services.export_termset(
                settings, args.volume_id, args.name, overwrite=args.overwrite
            )
            print(f"{saved.entries} entries saved to term set {saved.name!r}")
            _result(saved)
            return 0
    except (TermsetError, FileExistsError) as exc:
        _say_error(str(exc))
        _OUT.fail(type(exc).__name__, str(exc))
        return ExitCode.USAGE
    if cmd == "lines":
        lines = services.notebook_lines(
            settings, args.volume_id, args.kind, args.key, limit=args.limit
        )
        for ln in lines:
            print(f"#{ln.segment_id}: {ln.source}\n   → {ln.text or '(chưa dịch)'}")
        _result(lines)
        return 0
    usage = services.notebook_usage(settings, args.volume_id)
    for e in usage.entries:
        miss = f", {e.missing} thiếu “{e.target}”" if e.missing else ""
        print(f"{e.kind:<9} {e.label}: {e.hits} dòng{miss}")
    for n in usage.nested:
        print(f"! “{n.inner}” ({n.inner_entry}) nằm trong “{n.outer}” ({n.outer_entry})")
    _result(usage)
    return 0


def _style(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.bible.style_presets import PresetError
    from yomiflow.usecases import services

    try:
        if args.style_cmd == "apply":
            view = services.bible_view(settings, args.volume_id)
            mode: Literal["replace", "append"] = "append" if args.append else "replace"
            saved = services.apply_style_preset(
                settings, args.volume_id, args.name, revision=view.revision, mode=mode
            )
            print(f"style notes set from {args.name!r}")
            _result(saved)
            return 0
        if args.style_cmd == "save":
            text = args.text
            if text.startswith("@"):
                text = Path(text[1:]).read_text(encoding="utf-8")
            preset = services.save_style_preset(settings, args.name, text)
            print(f"preset {preset.name!r} saved")
            _result(preset)
            return 0
        if args.style_cmd == "rm":
            services.delete_style_preset(settings, args.name)
            print(f"preset {args.name!r} deleted")
            _result({"deleted": args.name})
            return 0
    except PresetError as exc:
        _say_error(str(exc))
        _OUT.fail("PresetError", str(exc))
        return ExitCode.USAGE
    presets = services.list_style_presets(settings)
    for p in presets:
        kind = "có sẵn" if p.builtin else "của bạn"
        print(f"{p.name} ({kind}) — {p.label}\n   {p.text}")
    _result(presets)
    return 0


def _reference(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.usecases import services

    vid, cmd = args.volume_id, args.reference_cmd
    if cmd == "add":
        added = services.add_reference(settings, vid, args.path)
        st = added.stats
        print(
            f"{added.file_name}: {st.chapters_matched}/{st.chapters_en} chương khớp, "
            f"{st.paragraphs_aligned}/{st.paragraphs_en} đoạn ({st.share:.0%}) căn chắc chắn"
        )
        print("tệp chỉ nằm trên máy này; `reference learn` mới gửi trích đoạn cho model")
        _result(added)
        return 0
    if cmd == "learn":
        res = services.learn_from_reference(settings, vid, progress=_progress)
        if res.dry_run:
            print(f"--dry-run: {res.batches} lô, sổ tay không đổi")
        else:
            print(
                f"sổ tay: thêm {res.added}, cập nhật {res.updated}, khớp {res.confirmed}, "
                f"gợi ý {res.proposals} (chờ duyệt); bỏ {res.dropped} câu trả lời không có trong "
                "bản dịch"
            )
        for line in res.kept:
            print(f"  giữ lựa chọn của bạn: {line}")
        _result(res)
        if res.failed_batches:
            _say_warning(
                f"{res.failed_batches}/{res.batches} lô lỗi; chạy lại để thử lại", stream=sys.stdout
            )
            return 1
        return 0
    if cmd == "examples":
        view_ex = services.style_examples(settings, vid)
        if args.auto or args.set or args.clear:
            ids = None if args.auto else ([] if args.clear else list(args.set))
            services.set_style_examples(settings, vid, ids=ids, revision=view_ex.revision)
            view_ex = services.style_examples(settings, vid)
            print(f"{len(view_ex.chosen)} đoạn văn mẫu cho bộ truyện")
        else:
            for c in view_ex.candidates:
                print(f"{c.id} (chương {c.chapter}, {c.words} chữ)\n   {c.target[:160]}")
            print(f"đang dùng {len(view_ex.chosen)} đoạn văn mẫu")
        _result(view_ex)
        return 0
    if cmd == "remove":
        removed = services.remove_reference(settings, vid)
        print("đã xóa bản căn chỉnh" if removed else "tập này chưa có bản dịch tham khảo")
        _result({"removed": removed})
        return 0
    view = services.reference_view(settings, vid)
    if view is None:
        print(f"tập {vid} chưa có bản dịch tham khảo: `yomiflow reference {vid} add <tệp>`")
    else:
        st = view.stats
        cost = "chưa rõ giá" if view.learn_usd is None else about_usd(view.learn_usd)
        if view.learn_quota is not None:
            cost = f"dùng hạn mức gói thuê bao của {view.learn_quota}"
        print(
            f"{view.file_name}: {st.chapters_matched}/{st.chapters_en} chương, "
            f"{st.share:.0%} đoạn căn chắc chắn; học: {view.learn_calls} lần gọi, {cost}"
            + (" (tập đã đổi: thêm lại tệp)" if view.stale else "")
        )
    _result(view)
    return 0
