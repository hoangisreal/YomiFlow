"""Default data dir: env override → legacy ./data (kept, with a hint) → per-OS user data dir.

The desktop app has no meaningful working directory, so `./data` cannot stay the default
(ADR-0013).
"""

import logging
from pathlib import Path

import platformdirs
import pytest

from yomiflow.shared.paths import default_data_dir
from yomiflow.usecases.config import Settings


def test_env_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "yomiflow.db").touch()
    monkeypatch.setenv("YOMIFLOW_DATA_DIR", str(tmp_path / "elsewhere"))
    assert default_data_dir() == tmp_path / "elsewhere"
    assert Settings().data_dir == tmp_path / "elsewhere"


def test_legacy_cwd_data_is_kept_with_a_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YOMIFLOW_DATA_DIR", raising=False)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "yomiflow.db").touch()
    with caplog.at_level(logging.INFO, logger="yomiflow.shared.paths"):
        assert default_data_dir() == Path("data")
    assert platformdirs.user_data_dir("YomiFlow", appauthor=False) in caplog.text


def test_os_user_data_dir_otherwise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YOMIFLOW_DATA_DIR", raising=False)
    (tmp_path / "data").mkdir()  # a stray ./data without our DB is not ours
    expected = Path(platformdirs.user_data_dir("YomiFlow", appauthor=False))
    assert default_data_dir() == expected
    assert expected.is_absolute()
