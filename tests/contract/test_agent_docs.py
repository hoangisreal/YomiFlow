"""Keep agent documentation (`AGENTS.md`, `CLAUDE.md`, `.claude/rules/`, `SKILL.md`,
`docs/ARCHITECTURE.md`) aligned with the repository layout and paid CLI contract."""

from __future__ import annotations

import re

import pytest
from support.paths import REPO_ROOT

from yomiflow.cli import PAID_COMMANDS

pytestmark = pytest.mark.contract

_BACKTICK = re.compile(r"`([^`\n]+)`")
_PATH_PREFIXES = ("src/yomiflow/", "desktop/", "docs/", "tests/", "scripts/", ".claude/")
_DOC_FILES = (
    "AGENTS.md",
    "CLAUDE.md",
    "docs/ARCHITECTURE.md",
)


def _rule_files() -> list[str]:
    return sorted(
        str(p.relative_to(REPO_ROOT))
        for p in (REPO_ROOT / ".claude/rules").glob("*.md")
        if not p.name.startswith("local-")
    )


def _is_checkable_path(token: str) -> bool:
    if not token.startswith(_PATH_PREFIXES):
        return False
    if any(ch in token for ch in "*<>{}[]… "):
        return False
    return not (token.endswith("...") or token.startswith("desktop/sidecar-dist"))


def test_backticked_repo_paths_exist() -> None:
    missing: list[str] = []
    for rel in (*_DOC_FILES, *_rule_files()):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        for token in _BACKTICK.findall(text):
            cleaned = token.split(":", 1)[0].rstrip("/")
            if _is_checkable_path(cleaned) and not (REPO_ROOT / cleaned).exists():
                missing.append(f"{rel}: `{token}`")
    assert not missing, f"stale paths in agent docs: {missing}"


def test_rule_frontmatter_globs_match_files() -> None:
    dead: list[str] = []
    for rel in _rule_files():
        text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert text.startswith("---\n"), f"{rel}: missing YAML frontmatter"
        front = text.split("---\n", 2)[1]
        in_paths = False
        globs: list[str] = []
        for line in front.splitlines():
            if line.strip() == "paths:":
                in_paths = True
                continue
            if in_paths and line.startswith("  - "):
                globs.append(line.removeprefix("  - ").strip().strip("\"'"))
            elif in_paths and line and not line.startswith(" "):
                in_paths = False
        assert globs, f"{rel}: empty paths: frontmatter"
        for pattern in globs:
            if not any(REPO_ROOT.glob(pattern)):
                dead.append(f"{rel}: {pattern}")
    assert not dead, f"dead .claude/rules globs: {dead}"


def test_skill_lists_every_paid_command() -> None:
    skill = (REPO_ROOT / "docs/agents/SKILL.md").read_text(encoding="utf-8")
    missing = sorted(cmd for cmd in PAID_COMMANDS if f"`{cmd}`" not in skill)
    assert not missing, f"docs/agents/SKILL.md missing PAID_COMMANDS: {missing}"


def test_agent_doc_line_budgets() -> None:
    agents_lines = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    assert len(agents_lines) <= 100, f"AGENTS.md has {len(agents_lines)} lines (limit 100)"
    for rel in _rule_files():
        lines = (REPO_ROOT / rel).read_text(encoding="utf-8").splitlines()
        assert len(lines) <= 60, f"{rel} has {len(lines)} lines (limit 60)"
