"""Repository root resolution and dynamic script loader shared across test subdirectories."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT: Path = Path(__file__).resolve().parents[2]


def load_script(rel_path: str, *, module_name: str | None = None) -> ModuleType:
    """Import a standalone script under ``REPO_ROOT`` by repo-relative path."""
    path = REPO_ROOT / rel_path
    name = module_name or path.stem
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None, f"cannot load {rel_path}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
