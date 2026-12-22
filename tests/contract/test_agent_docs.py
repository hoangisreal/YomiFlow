"""Keep the agent docs true and small.

`AGENTS.md` (always loaded) routes to one `.claude/rules/*.md` per area (rules plus a map *file →
symbols*), so an agent opens the region it needs instead of a whole module. That only saves
anything while the maps are right: every path, symbol, table, command and prompt version named
there is checked against the code, and size budgets keep the files from growing back."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest
from support.paths import REPO_ROOT

from yomiflow.cli import PAID_COMMANDS, ExitCode
from yomiflow.cli.app import _COMMANDS

pytestmark = pytest.mark.contract

AGENTS = "AGENTS.md"
SKILL = "docs/agents/SKILL.md"
ARCHITECTURE = "docs/ARCHITECTURE.md"
STORE_RULE = ".claude/rules/store-sqlite.md"

# Docs name files relative to one of these, whichever reads best in the area.
_ROOTS = ("", "src/yomiflow/", "desktop/app/src/", "tests/", ".claude/rules/")
_CODE_DIRS = (
    "src",
    "desktop/app/src",
    "desktop/src-tauri/src",
    "scripts",
    "desktop/scripts",
    "tests",
)
_CODE_SUFFIXES = frozenset({".py", ".ts", ".tsx", ".rs", ".sql", ".css"})
_FILE_SUFFIX = re.compile(r"\.(py|md|tsx?|rs|sql|toml|json|css|ya?ml|lock)$")
# Files and folders of the user's machine or build output: named in the docs, not in the repo.
_NOT_IN_REPO = frozenset(
    {
        "config.toml",
        "xungho.toml",  # the user's own; the shipped table is bible/xungho.toml
        "app-settings.json",
        "bench/out/",
        *(f"{d}/" for d in ("backups", "books", "fonts", "locks", "logs", "out", "references")),
        *(f"{d}/" for d in ("style_presets", "termsets")),
    }
)
# Small leaf helpers: reading the file is cheaper than a rule about it.
_NO_RULE = frozenset({"__init__.py", "awake.py", "errors.py", "filelock.py", "opener.py"})

_FENCE = re.compile(r"^```.*?^```$", re.MULTILINE | re.DOTALL)
_BACKTICK = re.compile(r"`([^`\n]+)`")
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_MAP_ITEM = re.compile(r"^- `[^`\n]+`[,:].*(?:\n  .*)*", re.MULTILINE)


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def _rule_files() -> list[str]:
    return sorted(
        p.relative_to(REPO_ROOT).as_posix()
        for p in (REPO_ROOT / ".claude/rules").glob("*.md")
        if not p.name.startswith("local-")
    )


def _docs() -> list[str]:
    return [AGENTS, "CLAUDE.md", ARCHITECTURE, SKILL, *_rule_files()]


def _tokens(text: str) -> list[str]:
    return _BACKTICK.findall(_FENCE.sub("", text))


def _resolve(token: str) -> Path | None:
    for root in _ROOTS:
        path = REPO_ROOT / root / token
        if path.exists():
            return path
    return None


def _names_a_path(token: str) -> bool:
    if not re.fullmatch(r"[A-Za-z0-9_./-]+", token) or token.startswith(("/", ".", "-")):
        return token.startswith((".claude/", ".github/")) and "*" not in token
    if token in _NOT_IN_REPO:
        return False
    if _FILE_SUFFIX.search(token) or token.endswith("/"):
        return True
    # `src/yomiflow/epub` is a path, `anh/em` is a pair of pronouns.
    return "/" in token and (REPO_ROOT / token.split("/", 1)[0]).is_dir()


def _globs(rel: str) -> list[str]:
    front = _read(rel).split("---\n", 2)[1]
    return [g.strip("\"'") for g in re.findall(r"^  - (.+)$", front, re.MULTILINE)]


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
        if _names_a_path(token) and _resolve(token) is None
    ]
    assert not missing, f"stale paths in agent docs: {missing}"


def test_map_items_name_symbols_their_file_defines() -> None:
    """``- `store/db.py`: `connect`, …``: each name is defined in the file it is listed under."""
    wrong: list[str] = []
    checked = 0
    for rel in _rule_files():
        for item in _MAP_ITEM.findall(_read(rel)):
            current: Path | None = None
            for token in _BACKTICK.findall(item):
                if _names_a_path(token):
                    found = _resolve(token)
                    current = found if found is not None and found.is_file() else None
                elif current is not None and _IDENTIFIER.fullmatch(token):
                    checked += 1
                    if not _defines(current, token):
                        wrong.append(f"{rel}: `{token}` is not defined in {current.name}")
    assert checked > 200  # the item pattern still sees the maps
    assert not wrong, f"stale symbols in agent docs: {wrong}"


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


def test_rule_frontmatter_globs_match_files() -> None:
    dead: list[str] = []
    for rel in _rule_files():
        assert _read(rel).startswith("---\npaths:\n"), f"{rel}: missing paths: frontmatter"
        globs = _globs(rel)
        assert globs, f"{rel}: empty paths: frontmatter"
        dead += [f"{rel}: {g}" for g in globs if not any(REPO_ROOT.glob(g))]
    assert not dead, f"dead .claude/rules globs: {dead}"


def test_every_module_has_a_rule_and_agents_md_routes_to_every_rule() -> None:
    # Codex, Cursor and others read AGENTS.md only: a rule it does not name is invisible to them.
    routed = set(re.findall(r"`([\w-]+\.md)` \|", _read(AGENTS)))
    assert routed == {Path(r).name for r in _rule_files()}
    globs = [g for rel in _rule_files() for g in _globs(rel)]
    modules = [
        path.relative_to(REPO_ROOT)
        for path in (REPO_ROOT / "src/yomiflow").rglob("*.py")
        if path.name not in _NO_RULE
    ]
    bare = [m.as_posix() for m in modules if not any(m.full_match(g) for g in globs)]
    assert not bare, f"modules no .claude/rules file covers: {bare}"


def test_agents_md_warns_about_every_huge_file() -> None:
    """Opening one of these whole costs an agent 10k tokens or more."""
    text = _read(AGENTS)
    huge = [
        path.relative_to(REPO_ROOT / root).as_posix()
        for root in ("src/yomiflow", "desktop/app/src")
        for path in (REPO_ROOT / root).rglob("*")
        if path.suffix in {".py", ".ts", ".tsx"} and path.stat().st_size > 40_000
    ]
    assert len(huge) > 10
    assert not [f for f in huge if f"{f}`" not in text]


def test_every_prompt_version_constant_is_documented() -> None:
    """A changed prompt must bump its constant: an agent has to be able to find which one."""
    rules = "\n".join(_read(rel) for rel in _rule_files())
    constant = re.compile(r'^(\w*VERSION\w*) = f?"(?:[\w-]+-v\d|\{)', re.MULTILINE)
    names = {
        name
        for area in ("prescan", "translate", "align")
        for path in (REPO_ROOT / "src/yomiflow" / area).glob("*.py")
        for name in constant.findall(path.read_text(encoding="utf-8"))
    }
    assert len(names) > 10
    assert not sorted(n for n in names if f"`{n}`" not in rules)


def test_store_rule_lists_exactly_the_tables() -> None:
    sql = "\n".join(
        p.read_text(encoding="utf-8")
        for p in (REPO_ROOT / "src/yomiflow/store/migrations").glob("*.sql")
    )
    tables = {t for t in re.findall(r"^CREATE TABLE (\w+)", sql, re.M) if not t.endswith("_new")}
    listed = _read(STORE_RULE).split("\nTables\n", 1)[1].split("\n\n", 1)[0]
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
    limits |= dict.fromkeys(_rule_files(), (60, 4_000))
    for rel, (max_lines, max_chars) in limits.items():
        text = _read(rel)
        lines = len(text.splitlines())
        assert lines <= max_lines, f"{rel} has {lines} lines (limit {max_lines})"
        assert len(text) <= max_chars, f"{rel} has {len(text)} characters (limit {max_chars})"
