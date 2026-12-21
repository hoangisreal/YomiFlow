"""The public snapshot (ADR-0015) takes committed, allowed files only and blocks on secrets."""

import importlib.util
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
FAKE_KEY = "sk-" + "a1B2" * 8  # built at runtime: the repo itself must never hold a key shape


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "public_snapshot", ROOT / "desktop/scripts/public_snapshot.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _repo(tmp_path: Path, files: dict[str, str], executable: tuple[str, ...] = ()) -> Path:
    repo = tmp_path / "repo"
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
        if path in executable:
            (repo / path).chmod(0o755)
    # Pin what a contributor's global git config could change (signing, hooks) so the commit works.
    git = [
        *("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"),
        *("-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"),
    ]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    return repo


def test_allow_list_overlay_and_committed_only(tmp_path: Path) -> None:
    snap = _module()
    repo = _repo(
        tmp_path,
        {
            "src/yomiflow/a.py": "x = 1\n",
            "AGENTS.md": "agent guide\n",
            "CLAUDE.md": "pointer to AGENTS.md\n",
            # The specific allow entry beats the generic `.claude/` deny; the rest stays private.
            ".claude/rules/testing.md": "rule\n",
            ".claude/rules/local-owner.md": "maintainer only\n",
            ".claude/skills/paid/SKILL.md": "private workflow\n",
            ".claude/settings.json": "{}\n",
            "docs/TASKS.md": "private\n",
            "docs/handoffs/T1.md": "private\n",
            "research/notes.md": "private\n",
            "README.md": "readme\n",
            "public/CONTRIBUTING.md": "contribute\n",
            "public/.github/pull_request_template.md": "pr\n",
        },
    )
    (repo / ".env").write_text("DEEPSEEK_API_KEY=" + FAKE_KEY, encoding="utf-8")  # untracked
    (repo / "src/yomiflow/wip.py").write_text("y = 2\n", encoding="utf-8")  # uncommitted
    dest = tmp_path / "out"
    assert snap.main([str(dest), "--repo", str(repo), "--no-deny-words"]) == 0
    got = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert got == [
        ".claude/rules/testing.md",
        ".github/pull_request_template.md",
        "AGENTS.md",
        "CLAUDE.md",
        "CONTRIBUTING.md",
        "README.md",
        "src/yomiflow/a.py",
    ]


@pytest.mark.parametrize(
    ("path", "text", "reason"),
    [
        # A marked test double next to a real-looking key must not hide the real one.
        ("src/yomiflow/k.py", f"T = 'sk-test-0123456789abcdef'\nKEY = '{FAKE_KEY}'\n", "secret"),
        ("tests/fixtures/x.db", "sqlite", "forbidden file type"),
        ("src/yomiflow/n.py", "# Zorvath said hi\n", "denied word"),
        # A public doc pointing at a doc that stays private is a broken link for readers.
        ("README.md", "See [tasks](docs/TASKS.md).\n", "missing docs/TASKS.md"),
        # Code comments are read too: a private doc or an ADR that does not exist is a dead end.
        ("src/yomiflow/p.py", "# see docs/PLAN.md\n", "missing docs/PLAN.md"),
        ("src/yomiflow/q.py", "# why: ADR-0999\n", "missing ADR-0999"),
    ],
)
def test_blockers(tmp_path: Path, path: str, text: str, reason: str) -> None:
    snap = _module()
    repo = _repo(tmp_path, {path: text})
    deny = tmp_path / "deny.txt"
    deny.write_text("zorvath\n\n", encoding="utf-8")
    dest = tmp_path / "out"
    assert snap.main([str(dest), "--repo", str(repo), "--deny-words", str(deny)]) == 1
    problems = snap.scan(snap.select(snap.committed_files(repo)), ["zorvath"])
    assert any(reason in p for p in problems)
    assert all(FAKE_KEY not in p for p in problems)  # the finding never echoes the secret


def test_denied_words_match_whole_words_and_phrases_only() -> None:
    snap = _module()
    tree = {
        "a.md": b"The current renewal.\n",  # "ren" inside other words
        "b.py": b"# Ren said hi\n",
        "c.md": b"Chapter: Zorvath\n  Keep begins\n",  # phrase across a line break
    }
    problems = snap.scan(tree, ["Ren", "zorvath keep"])
    assert sorted(p.split(":")[0] for p in problems) == ["b.py", "c.md"]


def test_adr_refs_resolve_to_shipped_records_and_the_script_itself_is_exempt() -> None:
    snap = _module()
    tree = {
        "docs/adr/0001-a.md": b"",
        "src/x.py": b"# ADR-0001 ADR-0002\n",
        # The script names private paths on purpose: what to keep out.
        "desktop/scripts/public_snapshot.py": b'DENY = ("docs/TASKS.md",)  # ADR-0042\n',
    }
    assert snap.scan(tree, []) == ["src/x.py: points at missing ADR-0002"]


def test_the_private_word_list_is_read_by_default_and_required(tmp_path: Path) -> None:
    # Release audit: without --deny-words the scan silently skipped the private word list.
    snap = _module()
    repo = _repo(tmp_path, {"README.md": "the zorvath saga\n"})
    assert snap.main([str(tmp_path / "a"), "--repo", str(repo)]) == 2  # no data/deny-words.txt
    assert not (tmp_path / "a").exists()  # stopped before writing anything
    (repo / "data").mkdir()
    (repo / "data/deny-words.txt").write_text("zorvath\n", encoding="utf-8")  # untracked, private
    assert snap.main([str(tmp_path / "b"), "--repo", str(repo)]) == 1  # found by default
    assert snap.main([str(tmp_path / "c"), "--repo", str(repo), "--no-deny-words"]) == 0


def test_scan_only_checks_every_committed_file_of_every_revision(tmp_path: Path) -> None:
    # In the public repo there is no overlay: the allow-list scan skipped CONTRIBUTING.md and
    # .github/ISSUE_TEMPLATE/, so a private name there would have been pushed unseen.
    snap = _module()
    repo = _repo(tmp_path, {"README.md": "readme\n", "CONTRIBUTING.md": "the zorvath saga\n"})
    words = tmp_path / "words.txt"
    words.write_text("zorvath\n", encoding="utf-8")
    scan = ["--scan-only", "--repo", str(repo), "--deny-words", str(words)]
    assert snap.main(scan) == 1
    first = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    (repo / "CONTRIBUTING.md").write_text("contribute\n", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "-c", "commit.gpgsign=false", "commit", "-qam", "fix"], check=True)
    assert snap.main(scan) == 0  # the tip is clean
    # A push publishes every new commit, not only the tip.
    assert snap.main([*scan, "--rev", first, "--rev", "HEAD"]) == 1
    assert sorted(p.name for p in tmp_path.iterdir()) == ["repo", "words.txt"]  # wrote nothing


@pytest.mark.skipif(sys.platform == "win32", reason="no POSIX file modes on Windows")
def test_the_snapshot_keeps_executable_files_executable(tmp_path: Path) -> None:
    # The pre-push hook lost its x bit in the snapshot; git ignores a hook it cannot execute.
    snap = _module()
    repo = _repo(
        tmp_path,
        {"desktop/scripts/pre-push": "#!/bin/sh\n", "README.md": "readme\n"},
        executable=("desktop/scripts/pre-push",),
    )
    out = tmp_path / "out"
    assert snap.main([str(out), "--repo", str(repo), "--no-deny-words"]) == 0
    assert os.access(out / "desktop/scripts/pre-push", os.X_OK)
    assert not os.access(out / "README.md", os.X_OK)


def test_refuses_a_non_empty_destination(tmp_path: Path) -> None:
    snap = _module()
    dest = tmp_path / "out"
    dest.mkdir()
    (dest / "old").write_text("x", encoding="utf-8")
    assert snap.main([str(dest), "--repo", str(ROOT)]) == 2


def test_this_repo_snapshot_is_clean() -> None:
    """Every committed file that would go public passes the scan (no key shapes, no DBs)."""
    if not (ROOT / ".git").exists():
        pytest.skip("source tarball, not a git checkout: nothing committed to snapshot")
    snap = _module()
    tree = snap.select(snap.committed_files(ROOT))
    # Contributor/agent context ships (ADR-0015); maintainer notes do not.
    assert {"LICENSE", "AGENTS.md", "CLAUDE.md", ".claude/rules/testing.md"} <= tree.keys()
    assert {"docs/ARCHITECTURE.md", "docs/adr/README.md"} <= tree.keys()
    assert not any(p.startswith((".claude/rules/local-", ".claude/skills/")) for p in tree)
    assert not any(p.startswith(("docs/handoffs/", "research/", "bench/corpus/")) for p in tree)
    # The internal decision log and plans stay private; the ADRs replace them.
    assert not any(p.startswith(("docs/DECISIONS", "docs/PLAN", "docs/design/")) for p in tree)
    assert snap.scan(tree, []) == []


def test_public_tests_find_what_they_load() -> None:
    """Tests ship whole, so every repo file a test loads by path must ship too (public CI)."""
    snap = _module()
    loaded = {
        m.group(1)
        for test in (ROOT / "tests").rglob("test_*.py")
        for m in re.finditer(
            r'(?:ROOT /|load_script\()\s*"([\w/.-]+\.\w+)"',
            test.read_text(encoding="utf-8"),
        )
    }
    assert "desktop/scripts/public_snapshot.py" in loaded
    assert snap.allowed("tests/contract/test_public_snapshot.py")
    assert sorted(p for p in loaded if not snap.allowed(p)) == []
