"""`run` resumes and every RunStats command keeps the exit-code contract (docs/agents/SKILL.md)."""

import json
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.translate.state import RunStats
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli import ExitCode


def _epub(tmp_path: Path) -> Path:
    return build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "One", SCENE_BREAK_BODY)])


def _result_line(out: str) -> dict[str, Any]:
    row: dict[str, Any] = json.loads(out.splitlines()[-1])
    assert row["event"] == "result"
    return row


def _run_argv(tmp_path: Path) -> list[str]:
    out = str(tmp_path / "o.epub")
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    return [*data, "run", str(_epub(tmp_path)), "--series", "S", "-o", out]


def test_run_resumes_the_volume_it_already_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Audit 2026-12-13: a rerun of `run` (what Ctrl-C tells the user to do) died on
    # "already imported" instead of continuing the same volume.
    argv = _run_argv(tmp_path)
    assert cli.main(argv) == ExitCode.OK
    first = _result_line(capsys.readouterr().out)["data"]
    assert first["volume_id"] == 1 and first["resumed"] is False
    assert cli.main(argv) == ExitCode.OK
    captured = capsys.readouterr()
    second = _result_line(captured.out)["data"]
    assert second["volume_id"] == 1 and second["resumed"] is True
    assert second["stats"]["segments_failed"] == 0 and second["export"]["output"]
    assert "resuming volume 1" in captured.err
    assert cli.main(["--data-dir", str(tmp_path / "d"), "--json", "list"]) == 0
    assert len(_result_line(capsys.readouterr().out)["data"]) == 1  # no second copy


def test_run_stops_before_translating_when_a_phase1_map_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.usecases import services

    translated: list[int] = []

    def translate(*_a: object, **_k: object) -> RunStats:
        translated.append(1)
        return RunStats()

    monkeypatch.setattr(services, "prescan_map_failures", lambda *_a, **_k: [1])
    monkeypatch.setattr(services, "translate", translate)
    assert cli.main(_run_argv(tmp_path)) == ExitCode.ERROR
    row = _result_line(capsys.readouterr().out)
    assert row["ok"] is False and row["error"]["type"] == "MapFailed"
    assert row["data"]["volume_id"] == 1 and row["data"]["map_failed_chapters"] == [1]
    assert not translated and not (tmp_path / "o.epub").exists()


def test_run_exits_1_when_segments_failed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from yomiflow.usecases import services

    monkeypatch.setattr(services, "translate", lambda *_a, **_k: RunStats(segments_failed=3))
    assert cli.main(_run_argv(tmp_path)) == ExitCode.ERROR
    row = _result_line(capsys.readouterr().out)
    assert row["ok"] is False and row["error"]["type"] == "SegmentsFailed"
    assert row["data"]["stats"]["segments_failed"] == 3 and row["data"]["export"]["output"]


@pytest.mark.parametrize(
    ("command", "service", "extra"),
    [
        ("fix-pronouns", "fix_pronouns", []),
        ("retranslate-lines", "retranslate_segments", ["5"]),
        ("refine", "refine", []),
    ],
)
def test_stats_commands_exit_1_when_segments_failed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    service: str,
    extra: list[str],
) -> None:
    from yomiflow.usecases import services

    data = ["--data-dir", str(tmp_path / "d"), "--json", "--yes"]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(services, service, lambda *_a, **_k: RunStats(segments_failed=2))
    assert cli.main([*data, command, "1", *extra]) == ExitCode.ERROR
    row = _result_line(capsys.readouterr().out)
    assert row["error"]["type"] == "SegmentsFailed"
    assert row["data"]["stats"]["segments_failed"] == 2
    monkeypatch.setattr(services, service, lambda *_a, **_k: RunStats(segments_written=1))
    assert cli.main([*data, command, "1", *extra]) == ExitCode.OK


@pytest.mark.parametrize("command", ["translate", "refine"])
def test_chapters_that_do_not_exist_are_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    # Audit 2026-12-13: `translate --chapters 99` translated nothing and still said ok.
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, command, "1", "--chapters", "99"]) == ExitCode.USAGE
    row = _result_line(capsys.readouterr().out)
    assert row["error"]["type"] == "UsageError" and "99" in row["error"]["message"]
    # One wrong number among right ones: nothing runs, or the run would look complete.
    assert cli.main([*data, command, "1", "--chapters", "1", "99"]) == ExitCode.USAGE
    twice = ["--chapters", "99", "--chapters", "1"]
    assert cli.main([*data, command, "1", *twice]) == ExitCode.USAGE
    row = _result_line(capsys.readouterr().out)
    assert "99" in row["error"]["message"] and row["data"] is None


@pytest.mark.parametrize("command", ["translate", "refine"])
def test_chapters_without_a_number_is_not_the_whole_volume(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    # `--chapters $LIST` with an empty LIST paid for every chapter.
    with pytest.raises(SystemExit) as end:
        cli.main(["--data-dir", str(tmp_path / "d"), "--dry-run", command, "1", "--chapters"])
    assert end.value.code == ExitCode.USAGE
    assert "--chapters" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["import", "run"])
def test_missing_input_file_is_bad_input_without_a_traceback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    missing = str(tmp_path / "nope.epub")
    assert cli.main([*data, command, missing, "--series", "S"]) == ExitCode.BAD_INPUT
    captured = capsys.readouterr()
    row = _result_line(captured.out)
    assert row["error"]["type"] == "FormatError" and "nope.epub" in row["error"]["message"]
    assert "Traceback" not in captured.err


@pytest.mark.parametrize("json_mode", [False, True])
def test_a_rejected_value_is_a_usage_error_in_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], json_mode: bool
) -> None:
    # A blank search fails pydantic validation: the user sees why, not a stack trace.
    data = ["--data-dir", str(tmp_path / "d"), *(["--json"] if json_mode else [])]
    assert cli.main([*data, "replace", "1", "", "x"]) == ExitCode.USAGE
    captured = capsys.readouterr()
    assert "Traceback" not in captured.err
    if json_mode:
        assert _result_line(captured.out)["exit_code"] == ExitCode.USAGE
    else:
        assert "lỗi:" in captured.err and "at least 1 character" in captured.err


def test_verbose_json_keeps_the_same_exit_code(tmp_path: Path) -> None:
    # -v re-raises for the traceback; an agent must still read the same code as without it.
    data = ["--data-dir", str(tmp_path / "d"), "--json", "-v"]
    assert cli.main([*data, "replace", "1", "", "x"]) == ExitCode.USAGE


@pytest.mark.parametrize(
    "flag",
    [
        ["--budget", "nan"],  # nan compares false to everything: the cap never stopped a call
        ["--budget", "inf"],
        ["--budget", "-1"],  # was BudgetExceededError (exit 4), not a usage error
        ["--concurrency", "0"],  # config.toml already refused concurrency = 0
        ["--concurrency", "-3"],
    ],
)
def test_global_numbers_out_of_range_are_usage_errors(tmp_path: Path, flag: list[str]) -> None:
    argv = ["--data-dir", str(tmp_path / "d"), "--json", *flag, "list"]
    assert cli.main(argv) == ExitCode.USAGE


def test_config_budget_must_be_a_finite_number() -> None:
    from pydantic import ValidationError

    from yomiflow.usecases.config import Settings

    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValidationError):
            Settings(budget_usd=bad)
