"""Universal hermetic guards shared by the entire test suite.

Keep this root conftest intentionally small (options, markers, universal environment guards only):
domain-specific factories, builders and fakes live under ``tests/support/``.

Guards enforced for every test:
- Isolate ``XDG_CONFIG_HOME`` and ``YOMIFLOW_DATA_DIR`` into throwaway temp folders and clear
  ``YOMIFLOW_CONFIG`` so no test can read or mutate the developer's real config, library, or vault.
- Reset the in-memory secret store before and after every test.
- Disable OS sleep inhibitors (``awake.ENABLED = False``).
- Stub external Java ``epubcheck`` by default (unless marked ``@pytest.mark.epubcheck``) so export
  tests stay fast and deterministic on developer machines that have ``epubcheck`` on PATH.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from yomiflow.infra.llm import keys
from yomiflow.infra.system import awake
from yomiflow.usecases.library import export


@pytest.fixture(autouse=True)
def _hermetic_env(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[None]:
    cfg: Path = tmp_path_factory.mktemp("xdg-config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(cfg))
    # An exported YOMIFLOW_CONFIG would point config_path() (and app-settings.json, which the
    # Settings API writes) at the developer's real files.
    monkeypatch.delenv("YOMIFLOW_CONFIG", raising=False)
    # Tests use in-process providers and loopback servers. A host SOCKS proxy can make
    # even constructing an offline SDK client require an optional transport.
    for name in ("ALL_PROXY", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    # Settings() / the sidecar default to the per-user data dir: never the developer's library.
    monkeypatch.setenv("YOMIFLOW_DATA_DIR", str(tmp_path_factory.mktemp("yf-data")))
    keys.reset_for_tests()
    # Jobs and long CLI commands would start a real sleep inhibitor (systemd-inhibit).
    monkeypatch.setattr(awake, "ENABLED", False)
    # Export tests check YomiFlow's EPUB assembly, not Java's ~4 s epubcheck JVM startup.
    if request.node.get_closest_marker("epubcheck") is None:
        monkeypatch.setattr(export, "epubcheck_report", lambda _path, **_kw: None)
    yield
    keys.reset_for_tests()
