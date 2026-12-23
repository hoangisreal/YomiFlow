"""`yomiflow export`: the style flags and what is said about lines that need another pass."""

from __future__ import annotations

from pathlib import Path

import pytest

from yomiflow.content.epub.style import ExportStyle
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli.exports import _warn_export
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings
from yomiflow.usecases.library.export import ExportReport


@pytest.fixture
def styles(monkeypatch: pytest.MonkeyPatch) -> list[ExportStyle | None]:
    """The style each export was asked for (None: the saved one)."""
    asked: list[ExportStyle | None] = []

    def export(
        _settings: Settings, _volume_id: int, _output: str | None, **kw: object
    ) -> ExportReport:
        style = kw["style"]
        assert style is None or isinstance(style, ExportStyle)
        asked.append(style)
        return ExportReport(output="vi.epub")

    monkeypatch.setattr(services, "export", export)
    return asked


@pytest.mark.parametrize(
    ("flags", "changed"),
    [
        (["--font", "open-sans"], {"font_preset": "open-sans"}),
        (["--font-size", "110"], {"font_size_pct": 110}),
        (["--line-height", "1.6"], {"line_height": 1.6}),
        (["--align", "left"], {"text_align": "left"}),
        (["--indent", "0"], {"text_indent_em": 0.0}),  # zero is a choice, not "not given"
        (["--paragraph-gap", "0.5"], {"paragraph_gap_em": 0.5}),
        (["--no-subset"], {"subset_fonts": False}),
    ],
)
def test_a_style_flag_changes_only_its_own_property(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    styles: list[ExportStyle | None],
    flags: list[str],
    changed: dict[str, object],
) -> None:
    config = tmp_path / "config.toml"
    config.write_text("[export]\nline_height = 2.0\npage_margin_pct = 3.0\n", encoding="utf-8")
    monkeypatch.setenv("YOMIFLOW_CONFIG", str(config))
    saved = ExportStyle(line_height=2.0, page_margin_pct=3.0)
    assert cli.main(["--data-dir", str(tmp_path / "d"), "export", "1", *flags]) == 0
    assert styles == [saved.model_copy(update=changed)]


def test_without_style_flags_the_saved_style_is_used(
    tmp_path: Path, styles: list[ExportStyle | None]
) -> None:
    assert cli.main(["--data-dir", str(tmp_path / "d"), "export", "1"]) == 0
    assert styles == [None]


def test_a_style_out_of_range_is_a_usage_error(
    tmp_path: Path, styles: list[ExportStyle | None]
) -> None:
    argv = ["--data-dir", str(tmp_path / "d"), "export", "1", "--font-size", "500"]
    assert cli.main(argv) == cli.ExitCode.USAGE
    assert styles == []


COSTS_AGAIN = "phải dịch lại (tốn thêm tiền)"


@pytest.mark.parametrize(
    ("report", "said", "unsaid"),
    [
        ({"untranslated": 2, "long_untranslated": 1, "long_translated": 3}, COSTS_AGAIN, None),
        ({"pipeline_stale": True, "mismatched": 1, "long_translated": 3}, COSTS_AGAIN, None),
        # No reason to reimport: its price is not worth a warning.
        ({"long_translated": 3}, None, COSTS_AGAIN),
        ({"dry_run": 4}, "4 đoạn chỉ là bản chép tiếng Anh của --dry-run", None),
        ({"stale": 5}, "5 đoạn còn giữ chữ cũ", None),
        ({}, None, "đoạn"),
    ],
)
def test_export_warnings(
    capsys: pytest.CaptureFixture[str],
    report: dict[str, object],
    said: str | None,
    unsaid: str | None,
) -> None:
    _warn_export(ExportReport.model_validate({"output": "vi.epub", **report}))
    out = capsys.readouterr().out
    assert said is None or said in out
    assert unsaid is None or unsaid not in out
