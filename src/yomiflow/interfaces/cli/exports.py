"""The export command and its warnings."""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

from yomiflow.interfaces.cli.output import _result, _say_warning
from yomiflow.usecases.config import Settings

if TYPE_CHECKING:
    from yomiflow.usecases.library.export import ExportReport


def _export(args: argparse.Namespace, settings: Settings) -> int:
    from yomiflow.content.epub.style import ExportStyle
    from yomiflow.usecases import services

    style: ExportStyle | None = None
    overrides: dict[str, object] = {}
    if args.font is not None:
        overrides["font_preset"] = args.font
    if args.font_size is not None:
        overrides["font_size_pct"] = args.font_size
    if args.line_height is not None:
        overrides["line_height"] = args.line_height
    if args.align is not None:
        overrides["text_align"] = args.align
    if args.indent is not None:
        overrides["text_indent_em"] = args.indent
    if args.paragraph_gap is not None:
        overrides["paragraph_gap_em"] = args.paragraph_gap
    if args.no_subset:
        overrides["subset_fonts"] = False
    if overrides:
        style = ExportStyle.model_validate({**settings.export_style.model_dump(), **overrides})

    report = services.export(
        settings,
        args.volume_id,
        args.output,
        title=args.title,
        bilingual=args.bilingual,
        style=style,
    )
    print(report.model_dump_json(indent=2))
    _warn_export(report)
    _result(report)
    return 0


def _warn_export(report: ExportReport) -> None:
    """What export and run say about lines that stay English (one wording for both)."""
    _warn_stale(report)
    if report.untranslated:
        _say_warning(
            f"{report.untranslated} đoạn chưa có bản dịch nên vẫn là tiếng Anh; hãy dịch hết "
            "tập trước khi chia sẻ sách.",
            stream=sys.stdout,
        )
    if report.long_untranslated:
        _say_warning(
            f"trong đó {report.long_untranslated} đoạn quá dài, thường dịch lỗi mỗi lần chạy; "
            "hãy nhập lại tập (reimport) để cắt ngắn chúng, các đoạn ngắn giữ nguyên bản dịch.",
            stream=sys.stdout,
        )
    if report.long_translated and (report.long_untranslated or report.pipeline_stale):
        _say_warning(
            f"nhập lại cũng cắt {report.long_translated} đoạn quá dài đã dịch: bản dịch của chúng "
            "nằm lại ở tập cũ và phần đó phải dịch lại (tốn thêm tiền).",
            stream=sys.stdout,
        )
    if report.failed:
        _say_warning(
            f"{len(report.failed)} đoạn có bản dịch không khớp thẻ định dạng của sách nên vẫn là "
            "bản gốc; hãy sửa hoặc dịch lại các đoạn đó (danh sách ở mục failed).",
            stream=sys.stdout,
        )
    for i, warning in enumerate(report.validation_warnings):
        what = "lỗi có sẵn trong sách gốc" if i < report.source_faults else "tệp EPUB vừa xuất"
        _say_warning(f"{what}: {warning}", stream=sys.stdout)
    if not report.epubcheck_ran:
        _say_warning("epubcheck không chạy được nên chưa kiểm tra tệp.", stream=sys.stdout)
    elif (report.epubcheck or "OK").strip().upper() != "OK":
        _say_warning("epubcheck báo lỗi hoặc cảnh báo (xem mục epubcheck).", stream=sys.stdout)
    if report.dry_run:
        _say_warning(
            f"{report.dry_run} đoạn chỉ là bản chép tiếng Anh của --dry-run, chưa phải bản "
            "dịch; hãy dịch thật trước khi chia sẻ sách.",
            stream=sys.stdout,
        )
    if report.stale:
        _say_warning(
            f"{report.stale} đoạn còn giữ chữ cũ vì chưa dịch lại xong (mã QA 'stale'); "
            "hãy dịch lại các đoạn đó trước khi chia sẻ sách.",
            stream=sys.stdout,
        )


def _warn_stale(report: ExportReport) -> None:
    if not report.pipeline_stale:
        if report.mismatched:
            _say_warning(
                f"{report.mismatched} đoạn không còn khớp với sách gốc và vẫn là bản gốc. "
                "Hãy nhập lại tập (reimport).",
                stream=sys.stdout,
            )
        return
    if report.mismatched:
        _say_warning(
            f"tập được nhập bằng pipeline {report.imported_pipeline}, bản hiện tại là "
            f"{report.pipeline}; {report.mismatched} đoạn không còn khớp và vẫn là tiếng Anh. "
            "Hãy nhập lại tập (reimport).",
            stream=sys.stdout,
        )
    else:
        print(
            f"lưu ý: tập được nhập bằng pipeline {report.imported_pipeline}; mọi đoạn vẫn khớp "
            f"pipeline {report.pipeline}, đã ghi lại số pipeline cho tập."
        )
