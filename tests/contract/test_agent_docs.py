"""Keep the agent docs true, complete and small.

The root `AGENTS.md` (always loaded) routes to one `AGENTS.md` per source folder: rules plus a map
*file → symbols* naming every source file there, so an agent can find its way through the whole
codebase and open only the region it needs. Each has a one-line `CLAUDE.md` beside it, which is how
Claude Code loads it. That only helps while the maps are right and complete: every path, symbol,
table, command and prompt version named there is checked against the code, and size budgets keep
the files from growing back."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from support.paths import REPO_ROOT

from yomiflow.interfaces.cli import PAID_COMMANDS, ExitCode
from yomiflow.interfaces.cli.app import _COMMANDS

pytestmark = pytest.mark.contract

AGENTS = "AGENTS.md"
SKILL = "docs/agents/SKILL.md"
ARCHITECTURE = "docs/ARCHITECTURE.md"
STORE_DOC = "src/yomiflow/infra/store/AGENTS.md"

# Where folders with their own `AGENTS.md` may be (`desktop/` itself holds huge untracked trees).
_DOC_TREES = (
    "src/yomiflow",
    "desktop/app/src",
    "desktop/src-tauri/src",
    "desktop/scripts",
    "desktop/sidecar",
    "scripts",
    "tests",
)
_DOC_FOLDERS = ("desktop", "desktop/app", "desktop/src-tauri")
# Every source file under these is named by the nearest `AGENTS.md`.
_MAPPED_TREES = (
    "src/yomiflow",
    "desktop/app/src",
    "desktop/src-tauri/src",
    "desktop/scripts",
    "desktop/sidecar",
    "scripts",
    "bench",
)
# Folders too small for a doc of their own, mapped by a neighbour's.
_MAPPED_BY = {"bench": "scripts"}
# Built or downloaded trees that may hold other people's `AGENTS.md`.
_SKIP_DIRS = frozenset({"node_modules", "target", "dist", "sidecar-dist", "gen", "__pycache__"})

# ADR-0024: a doc may leave the layer out (`store/` is `src/yomiflow/infra/store/`).
LAYERS = ("interfaces", "usecases", "engines", "content", "infra", "infra/system", "shared")
# Docs name files relative to their own folder or one of these, whichever reads best.
_ROOTS = (
    "",
    "src/yomiflow/",
    *(f"src/yomiflow/{layer}/" for layer in LAYERS),
    "desktop/app/src/",
    "tests/",
)
_CODE_DIRS = (
    ".github/workflows",  # secrets and variables of the release
    "src",
    "desktop/app/src",
    "desktop/app/e2e",
    "desktop/src-tauri/src",
    "desktop/sidecar",
    "scripts",
    "desktop/scripts",
    "bench",
    "tests",
)
_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".mjs", ".rs", ".sql", ".css", ".yml"})
_FILE_SUFFIX = re.compile(r"\.(py|md|tsx?|mjs|rs|sql|toml|json|css|ya?ml|lock)$")
# Files and folders of the user's machine or build output: named in the docs, not in the repo.
_NOT_IN_REPO = frozenset(
    {
        "config.toml",
        "xungho.toml",  # the user's own; the shipped table is bible/xungho.toml
        "app-settings.json",
        "yomiflow.db.migrate.lock",
        "latest.json",  # updater manifest, a file of the release
        "bench/out/",
        *(f"{d}/" for d in ("backups", "books", "fonts", "locks", "logs", "out", "references")),
        *(f"{d}/" for d in ("style_presets", "termsets")),
    }
)

_FENCE = re.compile(r"^```.*?^```$", re.MULTILINE | re.DOTALL)
_BACKTICK = re.compile(r"`([^`\n]+)`")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAP_ITEM = re.compile(r"^- `[^`\n]+`[,:].*(?:\n  .*)*", re.MULTILINE)


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _area_docs() -> list[str]:
    found = [
        path.relative_to(REPO_ROOT).as_posix()
        for tree in _DOC_TREES
        for path in (REPO_ROOT / tree).rglob(AGENTS)
        if not _SKIP_DIRS & set(path.relative_to(REPO_ROOT).parts)
    ]
    found += [f"{d}/{AGENTS}" for d in _DOC_FOLDERS if (REPO_ROOT / d / AGENTS).is_file()]
    return sorted(found)


def _docs() -> list[str]:
    human = [
        "CONTRIBUTING.md",
        "docs/CLI.md",
        "docs/DEVELOPING.md",
        "docs/MAINTAINING.md",
        ARCHITECTURE,
    ]
    return [AGENTS, "CLAUDE.md", SKILL, *human, *_area_docs()]


def _tokens(text: str) -> list[str]:
    return _BACKTICK.findall(_FENCE.sub("", text))


def _resolve(token: str, doc: str) -> Path | None:
    """The file or folder ``token`` names when ``doc`` says it."""
    here = Path(doc).parent.as_posix()
    for root in (f"{here}/", *_ROOTS):
        path = REPO_ROOT / root / token
        if path.exists():
            return path
    return None


def _names_a_path(token: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", token) or token.startswith(("/", ".", "-")):
        return token.startswith(".github/") and "*" not in token
    if token in _NOT_IN_REPO:
        return False
    if _FILE_SUFFIX.search(token) or token.endswith("/"):
        return True
    # `src/yomiflow/shared` is a path, `anh/em` is a pair of pronouns.
    return "/" in token and (REPO_ROOT / token.split("/", 1)[0]).is_dir()


@cache
def _code_words() -> frozenset[str]:
    """Every identifier in the code (not in this file, which would vouch for itself)."""
    words: set[str] = set()
    for folder in _CODE_DIRS:
        for path in (REPO_ROOT / folder).rglob("*"):
            if path.suffix in _CODE_SUFFIXES and path != Path(__file__).resolve():
                words.update(_IDENTIFIER.findall(path.read_text(encoding="utf-8")))
    return frozenset(words)


def _defines(path: Path, name: str) -> bool:
    """Whether ``path`` defines ``name``: function, class, constant, field, type or component."""
    n = re.escape(name)
    if path.suffix == ".py":
        pattern = rf"^\s*(?:(?:async )?def|class|type) {n}\b|^\s*{n}(?:: [^\n]+)? ?="
    else:
        pattern = rf"\b(?:function|const|class|type|interface|fn|struct) {n}\b"
    return re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE) is not None


def test_backticked_repo_paths_exist() -> None:
    missing = [
        f"{rel}: `{token}`"
        for rel in _docs()
        for token in _tokens(_read(rel))
        if _names_a_path(token) and _resolve(token, rel) is None
    ]
    assert not missing, f"stale paths in agent docs: {missing}"


def test_map_items_name_symbols_their_file_defines() -> None:
    """``- `db.py`: `connect`, …``: each name is defined in the file it is listed under."""
    wrong: list[str] = []
    checked = 0
    for rel in _area_docs():
        for item in _MAP_ITEM.findall(_read(rel)):
            current: Path | None = None
            for token in _BACKTICK.findall(item):
                if _names_a_path(token):
                    found = _resolve(token, rel)
                    current = found if found is not None and found.is_file() else None
                elif current is not None and _IDENTIFIER.fullmatch(token):
                    checked += 1
                    if not _defines(current, token):
                        wrong.append(f"{rel}: `{token}` is not defined in {current.name}")
    assert not wrong, f"stale symbols in agent docs: {wrong}"
    assert checked > 200  # the item pattern still sees the maps


def test_code_names_in_prose_exist() -> None:
    """Names with an underscore or a capital inside (``volume_lock``, ``RUN_KEYS``) are code."""
    code_like = re.compile(r"\w*[a-z0-9A-Z]_\w+|_\w+|[A-Z]{3,}|[A-Za-z]*[a-z][A-Z]\w*")
    unknown = [
        f"{rel}: `{token}`"
        for rel in _docs()
        for token in _tokens(_read(rel))
        if _IDENTIFIER.fullmatch(token)
        and code_like.fullmatch(token)
        and token not in _code_words()
    ]
    assert not unknown, f"names in agent docs that the code does not have: {unknown}"


def _source_files() -> list[str]:
    found = []
    for tree in _MAPPED_TREES:
        for path in (REPO_ROOT / tree).rglob("*"):
            rel = path.relative_to(REPO_ROOT)
            if (
                path.suffix in {".py", ".ts", ".tsx", ".rs"}
                and not _SKIP_DIRS & set(rel.parts)
                and path.name != "__init__.py"
                and ".test." not in path.name
                and not path.name.endswith(".d.ts")
            ):
                found.append(rel.as_posix())
    return found


def _doc_for(source: str) -> str | None:
    """The nearest `AGENTS.md` above ``source``, or the neighbour that maps its folder."""
    for folder in Path(source).parents:
        name = _MAPPED_BY.get(folder.as_posix(), folder.as_posix())
        if name != "." and (REPO_ROOT / name / AGENTS).is_file():
            return f"{name}/{AGENTS}"
    return None


def test_every_source_file_is_mapped() -> None:
    sources = _source_files()
    assert len(sources) > 150
    named = {
        doc: {p for t in _tokens(_read(doc)) if (p := _resolve(t, doc)) is not None}
        for doc in _area_docs()
    }
    unmapped = []
    for source in sources:
        doc = _doc_for(source)
        if doc is None or REPO_ROOT / source not in named[doc]:
            unmapped.append(f"{source} (in {doc})")
    assert not unmapped, f"source files no AGENTS.md names: {unmapped}"


def test_root_agents_md_routes_to_every_area() -> None:
    # Codex and others load only the docs from the root down to where they start: a folder the
    # root table does not name has a doc they never open.
    routed = {
        found
        for token in _tokens(_read(AGENTS))
        if token.endswith("/") and (found := _resolve(token, AGENTS)) is not None
    }
    lost = [doc for doc in _area_docs() if (REPO_ROOT / doc).parent not in routed]
    assert not lost, f"area docs the root AGENTS.md does not route to: {lost}"


def test_every_area_doc_is_loaded_by_claude_code() -> None:
    wrong = [
        doc
        for doc in _area_docs()
        if not (shim := (REPO_ROOT / doc).with_name("CLAUDE.md")).is_file()
        or shim.read_text(encoding="utf-8") != "@AGENTS.md\n"
    ]
    assert not wrong, f"AGENTS.md without a CLAUDE.md that imports it: {wrong}"


def test_agents_md_warns_about_every_huge_file() -> None:
    """Opening one of these whole costs an agent 10k tokens or more."""
    text = _read(AGENTS)
    huge = [
        path.relative_to(REPO_ROOT / root).as_posix()
        for root in ("src/yomiflow", "desktop/app/src")
        for path in (REPO_ROOT / root).rglob("*")
        if path.suffix in {".py", ".ts", ".tsx"} and path.stat().st_size > 40_000
    ]
    assert "locales/vi.ts" in huge  # the scan works
    assert not [f for f in huge if f"{f}`" not in text]


def test_every_prompt_version_constant_is_documented() -> None:
    """A changed prompt must bump its constant: an agent has to be able to find which one."""
    areas = "\n".join(_read(rel) for rel in _area_docs())
    constant = re.compile(r'^(\w*VERSION\w*) = f?"(?:[\w-]+-v\d|\{)', re.MULTILINE)
    names = {
        name
        for area in ("prescan", "translate", "align")
        for path in (REPO_ROOT / "src/yomiflow/engines" / area).glob("*.py")
        for name in constant.findall(path.read_text(encoding="utf-8"))
    }
    assert len(names) > 10
    assert not sorted(n for n in names if f"`{n}`" not in areas)


def test_store_doc_lists_exactly_the_tables() -> None:
    sql = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (REPO_ROOT / "src/yomiflow/infra/store/migrations").glob("*.sql")
    )
    tables = {t for t in re.findall(r"^CREATE TABLE (\w+)", sql, re.M) if not t.endswith("_new")}
    assert len(tables) > 15
    listed = _read(STORE_DOC).split("\n## Tables\n", 1)[1].split("\n\n", 1)[0]
    assert not sorted(t for t in tables if f"`{t}`" not in listed)


def test_skill_covers_the_cli_contract() -> None:
    skill = _read(SKILL)
    paid = skill.split("- Paid commands", 1)[1].split("refuse to run", 1)[0]
    assert set(re.findall(r"`([a-z-]+)`", paid)) == PAID_COMMANDS
    unnamed = [c for c in _COMMANDS if not re.search(rf"[` ]{c}[` ]", skill)]
    assert not unnamed, f"{SKILL} does not name the commands {unnamed}"
    codes = {int(c) for c in re.findall(r"^\| (\d+) \|", skill, re.MULTILINE)}
    assert codes == {int(c) for c in ExitCode}


def test_agent_doc_size_budgets() -> None:
    # Raise a limit only after moving out what an agent does not need every time.
    assert _read("CLAUDE.md").startswith("@AGENTS.md\n")  # Claude Code imports it, in one load
    limits = {AGENTS: (80, 6_000), "CLAUDE.md": (15, 800), ARCHITECTURE: (100, 7_500)}
    limits |= dict.fromkeys(_area_docs(), (60, 4_000))
    for rel, (max_lines, max_chars) in limits.items():
        text = _read(rel)
        lines = len(text.splitlines())
        assert lines <= max_lines, f"{rel} has {lines} lines (limit {max_lines})"
        assert len(text) <= max_chars, f"{rel} has {len(text)} characters (limit {max_chars})"
