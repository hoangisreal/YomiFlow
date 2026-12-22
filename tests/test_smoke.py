import importlib
import importlib.metadata

import pytest

import yomiflow
from yomiflow import cli

SUBPACKAGES = [
    "align",
    "epub",
    "segment",
    "store",
    "llm",
    "bible",
    "cli",
    "prescan",
    "translate",
    "qa",
    "web",
    "secrets",
    "services",
    "formats",
]


def test_version_is_set() -> None:
    # The installed package's metadata (pyproject.toml) and the code agree: a literal here
    # had to be edited by hand on every release (release audit).
    assert yomiflow.__version__ == importlib.metadata.version("yomiflow")


@pytest.mark.parametrize("name", SUBPACKAGES)
def test_subpackages_import(name: str) -> None:
    importlib.import_module(f"yomiflow.{name}")


def test_cli_without_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "usage: yomiflow" in capsys.readouterr().out


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert f"yomiflow {yomiflow.__version__}" in capsys.readouterr().out
