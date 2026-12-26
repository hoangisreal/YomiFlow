"""At a terminal a paid command asks once before its first paid call (ADR-0012)."""

import io
import sys
from pathlib import Path
from typing import Any

import pytest
from support.epub_builder import SCENE_BREAK_BODY, Chapter, build_epub

from yomiflow.engines.translate.state import RunStats
from yomiflow.infra.store import repo
from yomiflow.infra.store.db import open_db
from yomiflow.infra.store.errors import StoreError
from yomiflow.interfaces import cli
from yomiflow.interfaces.cli import ExitCode
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class _Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


class _Desk:
    """A person at a terminal with a library of one book; paid use cases only take notes."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.data = ["--data-dir", str(tmp_path / "d")]
        self.epub = str(
            build_epub(tmp_path / "b.epub", [Chapter("c.xhtml", "One", SCENE_BREAK_BODY)])
        )
        self.paid: list[str] = []
        self.monkeypatch = monkeypatch
        for name in ("prescan", "translate", "fix_pronouns", "run_queue", "probe_model"):
            monkeypatch.setattr(services, name, self._note(name))

    def _note(self, name: str) -> Any:
        def paid(*_args: Any, **_kwargs: Any) -> RunStats:
            self.paid.append(name)
            raise StoreError("stop here: the paid step was reached")

        return paid

    def type(self, answer: str, *argv: str, screen: tuple[str, ...] = ("stderr",)) -> int:
        """``screen``: the output streams that show on the terminal; the others are redirected."""
        self.monkeypatch.setattr("sys.stdin", _Terminal(answer))
        for name in ("stdout", "stderr"):
            self.monkeypatch.setattr(getattr(sys, name), "isatty", lambda n=name: n in screen)
        return cli.main([*self.data, *argv])


@pytest.fixture
def desk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> _Desk:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)  # no ./.env: nothing real is ever called
    at = _Desk(tmp_path, monkeypatch)
    assert cli.main([*at.data, "import", at.epub, "--series", "S"]) == 0
    capsys.readouterr()
    return at


@pytest.mark.parametrize("answer", ["", "\n", "n\n", "không\n", "yesterday\n"])
def test_anything_but_yes_spends_nothing(
    desk: _Desk, answer: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert desk.type(answer, "translate", "1") == ExitCode.USAGE
    out, err = capsys.readouterr()
    assert desk.paid == []
    assert "tiếp tục? [y/N]" in err and "USD" in err and "chưa gọi model nào" in err
    assert out == ""  # stdout stays clean for whoever pipes it


@pytest.mark.parametrize("answer", ["y\n", "YES\n", " có \n"])
def test_yes_starts_the_command(desk: _Desk, answer: str) -> None:
    desk.type(answer, "translate", "1")
    assert desk.paid == ["translate"]


@pytest.mark.parametrize(
    ("argv", "shown"),
    [
        (["prescan", "1"], "ước tính ~0."),
        (["translate", "1"], "ước tính <0.001 USD"),  # a book of a few lines
        (["queue", "S"], "ước tính ~0."),
        (["fix-pronouns", "1"], "mức trần 5.00 USD"),  # no estimate: the cap from the config
        (["probe"], "0.05 USD"),
    ],
)
def test_the_question_says_what_it_may_cost(
    desk: _Desk, argv: list[str], shown: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert desk.type("n\n", *argv) == ExitCode.USAGE
    assert shown in capsys.readouterr().err
    assert desk.paid == []


def test_an_estimate_too_small_for_three_decimals_is_not_shown_as_nothing(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli.spending, "_spend_estimate", lambda *_a: cli.spending._Price(2e-4))
    assert desk.type("n\n", "translate", "1") == ExitCode.USAGE
    assert "ước tính <0.001 USD" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["translate", "prescan", "queue"])
def test_the_question_says_that_reasoning_is_a_rough_part(
    desk: _Desk, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    what = "S" if command == "queue" else "1"
    rough = "đã gồm phần suy luận"
    assert desk.type("n\n", command, what) == ExitCode.USAGE
    assert rough not in capsys.readouterr().err
    levels = '[effort]\ntranslate = "low"\nprescan_map = "low"\n'
    Path("config.toml").write_text(levels, encoding="utf-8")
    assert desk.type("n\n", "--config", "config.toml", command, what) == ExitCode.USAGE
    assert rough in capsys.readouterr().err


def test_translating_alone_does_not_claim_the_reasoning_of_reading_ahead(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    Path("config.toml").write_text('[effort]\nprescan_map = "low"\n', encoding="utf-8")
    assert desk.type("n\n", "--config", "config.toml", "translate", "1") == ExitCode.USAGE
    assert "đã gồm phần suy luận" not in capsys.readouterr().err


def test_the_question_says_the_money_beside_a_subscription(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    def asked(models: str, *argv: str) -> str:
        Path("config.toml").write_text(models, encoding="utf-8")
        assert desk.type("n\n", "--config", "config.toml", *argv) == ExitCode.USAGE
        return capsys.readouterr().err

    reader = '[models]\nprescan_map = "codex-cli:g"\n'
    for argv in (["prescan", "1"], ["queue", "S"]):
        said = asked(reader, *argv)
        assert "ước tính ~0." in said and "phần của codex-cli:g dùng hạn mức gói" in said
    assert "hạn mức gói, không" not in asked(reader, "translate", "1")  # it reads nothing ahead
    writer = asked('[models]\ntranslate = "codex-cli:g"\n', "translate", "1")
    assert "codex-cli:g dùng hạn mức gói" in writer and "ước tính ~" not in writer
    unknown = asked('[models]\ntranslate = "openrouter:x/y"\n', "queue", "S")
    assert "có model chưa có giá" in unknown


def test_a_small_cap_or_small_spending_is_not_shown_as_nothing(
    tmp_path: Path, desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.type("n\n", "queue", "S", "--series-budget", "0.004")
    err = capsys.readouterr().err
    assert "mức trần cả bộ 0.004 USD" in err and "mức trần 5.00 USD mỗi tập" in err
    with open_db(Settings(data_dir=tmp_path / "d").db_path) as conn:
        repo.record_llm_call(
            conn, volume_id=1, purpose="p", provider="p", model="m", cost_usd=0.0004
        )
        conn.commit()
    assert cli.main([*desk.data, "list"]) == 0
    assert "<$0.001" in capsys.readouterr().out
    assert cli.main([*desk.data, "estimate", "--series", "S"]) == 0
    assert "spent so far <0.001 USD" in capsys.readouterr().out


def test_run_imports_first_then_asks_with_the_estimate(
    tmp_path: Path, desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    new = build_epub(tmp_path / "n.epub", [Chapter("c.xhtml", "New", SCENE_BREAK_BODY)])
    assert desk.type("n\n", "run", str(new), "--series", "New") == ExitCode.USAGE
    out, err = capsys.readouterr()
    assert "imported volume 2" in out and "ước tính ~0." in err
    assert desk.paid == []
    desk.type("y\n", "run", str(new), "--series", "New")  # the import is kept
    assert "resuming volume 2" in capsys.readouterr().out
    assert desk.paid == ["prescan"]


@pytest.mark.parametrize(
    "flags", [["--yes"], ["--budget", "1"], ["--json"], ["--all-models", "ollama:m"]]
)
def test_confirmed_scripted_and_free_runs_are_not_asked(
    desk: _Desk, flags: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    desk.type("n\n", *flags, "translate", "1")
    assert desk.paid == ["translate"]
    assert "[y/N]" not in capsys.readouterr().err


def test_a_dry_run_is_not_asked(desk: _Desk, capsys: pytest.CaptureFixture[str]) -> None:
    desk.type("n\n", "--dry-run", "translate", "1")
    assert "[y/N]" not in capsys.readouterr().err


def test_probe_asks_about_the_model_it_tries(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.type("n\n", "probe", "--model", "ollama:m")  # local, though the config's is paid
    assert desk.paid == ["probe_model"]
    argv = ["--all-models", "ollama:m", "probe", "--model", "deepseek:deepseek-flash"]
    assert desk.type("n\n", *argv) == ExitCode.USAGE
    assert desk.paid == ["probe_model"]
    assert "[y/N]" in capsys.readouterr().err


def test_a_command_that_calls_no_model_is_not_asked(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    assert desk.type("", "status", "1") == 0
    assert "[y/N]" not in capsys.readouterr().err


def test_a_question_nobody_could_see_is_not_asked(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    # `yomiflow translate 1 >log 2>&1` at a terminal waited for ever for an unseen question.
    assert desk.type("y\n", "translate", "1", screen=()) == ExitCode.USAGE
    err = capsys.readouterr().err
    assert desk.paid == [] and "[y/N]" not in err and "--budget" in err


def test_the_question_moves_to_stdout_when_only_that_is_the_screen(
    desk: _Desk, capsys: pytest.CaptureFixture[str]
) -> None:
    assert desk.type("n\n", "translate", "1", screen=("stdout",)) == ExitCode.USAGE
    out, err = capsys.readouterr()
    assert "tiếp tục? [y/N]" in out and "[y/N]" not in err
