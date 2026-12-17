"""Keep every test away from the developer's real config dir, data dir, secret store, keyring.

``cli.main`` opens the secret backend chosen under ``$XDG_CONFIG_HOME/yomiflow/secrets``
at startup; without this a test could read the real keyring or prompt for a vault password.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from yomiflow import awake
from yomiflow.llm import keys


@pytest.fixture(autouse=True)
def _hermetic_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    cfg: Path = tmp_path_factory.mktemp("xdg-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    # An exported YOMIFLOW_CONFIG would point config_path() (and app-settings.json, which the
    # Settings API writes) at the developer's real files.
    monkeypatch.delenv("YOMIFLOW_CONFIG", raising=False)
    # Settings() / the sidecar default to the per-user data dir: never the developer's library.
    monkeypatch.setenv("YOMIFLOW_DATA_DIR", str(tmp_path_factory.mktemp("yf-data")))
    keys.reset_for_tests()
    # Jobs and long CLI commands would start a real sleep inhibitor (systemd-inhibit).
    monkeypatch.setattr(awake, "ENABLED", False)
    yield
    keys.reset_for_tests()
