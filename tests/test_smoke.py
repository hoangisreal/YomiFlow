import importlib
import importlib.metadata
import pkgutil

import pytest

import yomiflow
from yomiflow.interfaces import cli

MODULES = [m.name for m in pkgutil.walk_packages(yomiflow.__path__, "yomiflow.")]


def test_version_is_set() -> None:
    # The installed package's metadata (pyproject.toml) and the code agree: a literal here
    # had to be edited by hand on every release (release audit).
    assert yomiflow.__version__ == importlib.metadata.version("yomiflow")


def test_every_module_imports() -> None:
    assert len(MODULES) > 100
    for name in MODULES:
        importlib.import_module(name)


def test_cli_without_args_prints_help(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([]) == 0
    assert "usage: yomiflow" in capsys.readouterr().out


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert f"yomiflow {yomiflow.__version__}" in capsys.readouterr().out
