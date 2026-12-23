"""Config dir: XDG override → Linux ~/.config/yomiflow → an existing legacy folder on
Windows/macOS (it holds the secret store, so it is never moved) → the OS config folder."""

import logging
import sys
from pathlib import Path

import platformdirs
import pytest

from yomiflow.shared import paths


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    os_dir = tmp_path / "AppData" / "Local" / "YomiFlow"
    monkeypatch.setattr(platformdirs, "user_config_dir", lambda *a, **k: str(os_dir))
    return tmp_path


def test_xdg_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "x"))
    monkeypatch.setattr(sys, "platform", "win32")
    assert paths.config_dir() == tmp_path / "x" / "yomiflow"


def test_linux_keeps_dot_config(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert paths.config_dir() == home / ".config" / "yomiflow"


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_os_folder_on_windows_and_macos(
    home: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(sys, "platform", platform)
    assert paths.config_dir() == home / "AppData" / "Local" / "YomiFlow"


def test_an_existing_legacy_folder_is_kept_with_a_hint(
    home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(paths, "_legacy_hinted", False)
    (home / ".config" / "yomiflow" / "secrets").mkdir(parents=True)
    with caplog.at_level(logging.INFO, logger="yomiflow.shared.paths"):
        assert paths.config_dir() == home / ".config" / "yomiflow"
    assert "AppData" in caplog.text
