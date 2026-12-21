"""The frontend's generated types come from desktop/app/openapi.json: it must match the code."""

import importlib.util

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT


def test_committed_openapi_matches_the_sidecar() -> None:
    spec = importlib.util.spec_from_file_location(
        "openapi_dump", ROOT / "desktop/scripts/openapi.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    committed = (ROOT / "desktop/app/openapi.json").read_text(encoding="utf-8")
    assert mod.schema() == committed, (
        "API changed: run `uv run python desktop/scripts/openapi.py desktop/app/openapi.json` "
        "and `pnpm --dir desktop/app gen:api`"
    )
