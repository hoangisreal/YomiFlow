"""CLI for agents: --json output contract, stable exit codes, paid-command confirmation."""

import json
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.content.epub.errors import EpubError
from yomiflow.infra.llm.cli import QuotaExhaustedError
from yomiflow.infra.llm.errors import (
    AccountError,
    BudgetExceededError,
    MissingAPIKeyError,
    TransientError,
)
from yomiflow.infra.secrets.backend import VaultLocked
from yomiflow.infra.store.errors import NotFoundError
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli import ExitCode, exit_code_for
from yomiflow.usecases.config import ConfigError


def _lines(out: str) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert rows and rows[-1]["event"] == "result"
    assert all(r["event"] == "progress" for r in rows[:-1])
    return rows


def _epub(tmp_path: Path) -> Path:
    return build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "One", SCENE_BREAK_BODY)])


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (BudgetExceededError("cap"), ExitCode.BUDGET),
        (QuotaExhaustedError("plan used up"), ExitCode.QUOTA),
        (AccountError("no credit", 402), ExitCode.QUOTA),
        (AccountError("bad key", 401), ExitCode.AUTH),
        (MissingAPIKeyError("no key"), ExitCode.AUTH),
        (VaultLocked("locked"), ExitCode.AUTH),
        (EpubError("not a zip"), ExitCode.BAD_INPUT),
        (ConfigError("bad"), ExitCode.USAGE),
        (NotFoundError("volume 9"), ExitCode.ERROR),
        (TransientError("timeout"), ExitCode.ERROR),
    ],
)
def test_exit_codes_are_stable(exc: Exception, code: ExitCode) -> None:
    assert exit_code_for(exc) == code


def test_short_command_prints_one_object(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # --json is accepted after the subcommand too.
    assert cli.main(["--data-dir", str(tmp_path / "d"), "list", "--json"]) == 0
    (row,) = _lines(capsys.readouterr().out)
    assert row == {
        "event": "result",
        "ok": True,
        "exit_code": 0,
        "command": "list",
        "data": [],
        "error": None,
    }


def test_long_command_streams_progress_then_the_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    argv = [*data, "run", str(_epub(tmp_path)), "--series", "S", "-o", str(tmp_path / "o.epub")]
    assert cli.main(argv) == 0
    captured = capsys.readouterr()
    rows = _lines(captured.out)  # every stdout line is JSON: human text went to stderr
    assert len(rows) > 1 and 0 <= rows[0]["fraction"] <= 1
    result = rows[-1]["data"]
    assert result["volume_id"] == 1 and result["stats"]["segments_failed"] == 0
    assert "imported volume 1" in captured.err

    assert cli.main([*data, "status", "1"]) == 0
    (status,) = _lines(capsys.readouterr().out)
    # A dry run's echo is the English source: status does not count it as translated.
    assert status["data"]["segments"] > 0 and status["data"]["translated"] == 0


def test_errors_and_usage_errors_still_end_with_a_result(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d"), "--json"]
    assert cli.main([*data, "export", "99"]) == ExitCode.ERROR
    (row,) = _lines(capsys.readouterr().out)
    assert (row["ok"], row["error"]["type"]) == (False, "NotFoundError")
    assert cli.main([*data, "no-such-command"]) == ExitCode.USAGE
    (row,) = _lines(capsys.readouterr().out)
    assert (row["exit_code"], row["error"]["type"]) == (2, "UsageError")
    bad = tmp_path / "bad.epub"
    bad.write_bytes(b"not a zip")
    assert cli.main([*data, "import", str(bad), "--series", "S"]) == ExitCode.BAD_INPUT


def test_unexpected_errors_help_version_and_no_command_keep_the_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d"), "--json"]
    # An OSError no handler expects (unwritable backup target) still ends with a result line.
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    code = cli.main([*data, "backup", "-o", str(blocker / "x.db")])  # parent is a file
    (row,) = _lines(capsys.readouterr().out)
    assert code != 0 and row["exit_code"] == code and row["error"]["type"]
    assert cli.main(["--json", "--version"]) == 0
    (row,) = _lines(capsys.readouterr().out)
    assert row["ok"] is True
    assert cli.main(["--json"]) == ExitCode.USAGE
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "UsageError"
    # No abbreviation can turn --json on inside argparse (past the stripping).
    with pytest.raises(SystemExit):
        cli.main(["--js", "list"])
    capsys.readouterr()


def test_handler_failures_carry_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    assert cli.main([*data, "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "bible-import", "1", str(tmp_path / "none.json")]) == 1
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "BadBible"
    assert cli.main([*data, "secrets", "set", "X"]) == ExitCode.USAGE  # would prompt
    (row,) = _lines(capsys.readouterr().out)
    assert "không kèm --json" in row["error"]["message"]


def test_queue_keeps_the_budget_exit_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.usecases import services

    def over_budget(*_a: object, **_k: object) -> services.QueueResult:
        exc = BudgetExceededError("budget 1.00 USD would be exceeded")
        return services.QueueResult(failed=1, error=f"BudgetExceededError: {exc}", cause=exc)

    monkeypatch.setattr(services, "run_queue", over_budget)
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--dry-run"]
    assert cli.main([*data, "queue", "S"]) == ExitCode.BUDGET
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "BudgetExceededError" and "cause" not in row["data"]


def test_json_lines_stay_whole_across_threads(capsys: pytest.CaptureFixture[str]) -> None:
    import threading

    def spam() -> None:
        for _ in range(200):
            cli.output._progress(0.5, "x" * 200)

    cli.output._OUT.reset(enabled=True)
    workers = [threading.Thread(target=spam) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    cli.output._OUT.reset(enabled=False)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 800 and all(json.loads(line)["event"] == "progress" for line in lines)


def test_gate_only_counts_the_models_a_command_uses() -> None:
    from yomiflow.usecases.config import ModelChoice, Settings

    s = Settings().all_on("ollama")  # free local model everywhere...
    s = s.model_copy(update={"prescan_map": ModelChoice.parse("deepseek:deepseek-flash")})
    assert cli.spending._spends(s, "translate") is False  # ...translate never uses prescan models
    assert cli.spending._spends(s, "prescan") is True
    assert cli.spending._spends(s, "run") is True


def test_paid_command_off_a_terminal_needs_a_confirmation(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env: nothing real is ever called
    data = ["--data-dir", str(tmp_path / "d"), "--json"]
    assert cli.main([*data, "translate", "1"]) == ExitCode.USAGE  # default config: DeepSeek
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "ConfirmationRequired"
    # Confirmed by a budget: the gate passes and the next real problem shows.
    assert cli.main([*data, "--budget", "1", "translate", "1"]) != ExitCode.USAGE
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] != "ConfirmationRequired"
    # Free models (echo, dry run) never ask.
    assert cli.main([*data, "--dry-run", "translate", "1"]) == ExitCode.ERROR
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "NotFoundError"


def test_json_mode_never_prompts_for_the_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from yomiflow.infra.secrets import backend
    from yomiflow.infra.secrets.vault import KdfParams
    from yomiflow.usecases.services import secrets_dir

    backend.setup(
        secrets_dir(), "vault", password="pw", kdf=KdfParams(memory_kib=64, iterations=1, lanes=1)
    )

    def no_prompt(_prompt: str) -> str:
        raise AssertionError("--json must not prompt")

    monkeypatch.setattr(cli.app, "_ask_secret", no_prompt)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env
    data = ["--data-dir", str(tmp_path / "d"), "--json", "--yes"]
    assert cli.main([*data, "--dry-run", "import", str(_epub(tmp_path)), "--series", "S"]) == 0
    capsys.readouterr()
    assert cli.main([*data, "translate", "1"]) == ExitCode.AUTH  # vault locked → no key
    (row,) = _lines(capsys.readouterr().out)
    assert row["error"]["type"] == "MissingAPIKeyError"
