"""The package tree is the architecture (ADR-0024): imports go down the layers, never up, two
packages never import each other, and no module grows too big to read in one go."""

from __future__ import annotations

import ast
import subprocess
import sys
from functools import cache

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract

PACKAGE = REPO_ROOT / "src" / "yomiflow"
# Top to bottom: a layer imports itself and the ones after it.
LAYERS = ("interfaces", "usecases", "engines", "content", "infra", "shared")
MAX_LINES = 900


def _modules() -> dict[str, str]:
    """Dotted name inside the package → path relative to it."""
    found = {}
    for path in PACKAGE.rglob("*.py"):
        rel = path.relative_to(PACKAGE)
        name = ".".join(rel.with_suffix("").parts)
        found[name.removesuffix("__init__").removesuffix(".")] = rel.as_posix()
    return found


def _imports(rel: str, modules: dict[str, str]) -> set[str]:
    """Modules of ours that ``rel`` imports: inside functions, for types, and by name in a string
    (``import_module``, ``resources.files``)."""
    out: set[str] = set()
    for node in ast.walk(ast.parse((PACKAGE / rel).read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
            assert "yomiflow" not in names, f"{rel}:{node.lineno}: import the module you need"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"{rel}:{node.lineno}: relative import"
            names = [f"{node.module}.{a.name}" for a in node.names]
            names = [
                n if n.removeprefix("yomiflow.") in modules else node.module or "" for n in names
            ]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names = [node.value] if node.value.removeprefix("yomiflow.") in modules else []
        out |= {n.removeprefix("yomiflow.") for n in names if n.startswith("yomiflow.")}
    return out


@cache
def _edges() -> list[tuple[str, str]]:
    modules = _modules()
    return [(name, dep) for name, rel in modules.items() for dep in _imports(rel, modules)]


def _package(module: str) -> str:
    """``infra.store.repo`` → ``infra.store``; a module directly in a layer stands for itself."""
    return ".".join(module.split(".")[:2])


def test_every_module_is_in_a_layer() -> None:
    # By file, not by `__init__.py`: a folder without one is importable too.
    assert {rel.split("/")[0] for rel in _modules().values()} == {"__init__.py", *LAYERS}


def test_imports_only_go_down() -> None:
    edges = _edges()
    assert len(edges) > 500  # the parser still sees the imports
    assert not [b for a, b in edges if a == ""]  # `yomiflow/__init__.py` stays import-free
    up = [
        f"{a} imports {b}"
        for a, b in edges
        if LAYERS.index(b.split(".")[0]) < LAYERS.index(a.split(".")[0])
    ]
    assert not up, f"imports against the layers (ADR-0024): {up}"


def test_packages_do_not_import_each_other_in_a_circle() -> None:
    deps: dict[str, set[str]] = {}
    for a, b in _edges():
        if _package(a) != _package(b):
            deps.setdefault(_package(a), set()).add(_package(b))
    done: set[str] = set()

    def visit(name: str, path: tuple[str, ...]) -> None:
        assert name not in path, f"import circle: {' → '.join((*path, name))}"
        if name not in done:
            for dep in sorted(deps.get(name, ())):
                visit(dep, (*path, name))
            done.add(name)

    for name in sorted(deps):
        visit(name, ())


def test_modules_stay_readable() -> None:
    big = [
        rel
        for rel in _modules().values()
        if len((PACKAGE / rel).read_text(encoding="utf-8").splitlines()) > MAX_LINES
    ]
    assert not big, f"split these modules, they pass {MAX_LINES} lines: {big}"


def test_starting_loads_no_font_library() -> None:
    """A fifth of the time the command line took to start, for the few runs that embed a font."""
    code = "import sys, yomiflow.interfaces.cli, yomiflow.interfaces.web.app; print(*sys.modules)"
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "yomiflow.content.epub.style" in run.stdout.split()
    assert "fontTools" not in run.stdout.split()
