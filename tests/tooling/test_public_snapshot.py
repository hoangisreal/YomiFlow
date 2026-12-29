"""The scan before a push (ADR-0015) reads committed files and blocks on secrets and names."""

import importlib.util
import subprocess
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
FAKE_KEY = "sk-" + "a1B2" * 8  # built at runtime: the repo itself must never hold a key shape


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "public_snapshot", ROOT / "scripts/public_snapshot.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    # Pin what a contributor's global git config could change (signing, hooks) so the commit works.
    git = [
        *("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"),
        *("-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"),
    ]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "x"], check=True)
    return repo


@pytest.mark.parametrize(
    ("path", "text", "reason"),
    [
        # A marked test double next to a real-looking key must not hide the real one.
        ("src/yomiflow/k.py", f"T = 'sk-test-0123456789abcdef'\nKEY = '{FAKE_KEY}'\n", "secret"),
        ("tests/fixtures/x.db", "sqlite", "forbidden file type"),
        ("src/yomiflow/n.py", "# Zorvath said hi\n", "denied word"),
        # A doc pointing at one that is not committed is a broken link for readers.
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
    assert snap.main(["--repo", str(repo), "--deny-words", str(deny)]) == 1
    problems = snap.scan(snap.committed_files(repo), ["zorvath"])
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


def test_adr_refs_resolve_to_records_and_the_tests_of_the_scan_are_exempt() -> None:
    snap = _module()
    tree = {
        "docs/adr/0001-a.md": b"",
        "src/x.py": b"# ADR-0001 ADR-0002\n",
        "tests/tooling/test_public_snapshot.py": b"docs/TASKS.md ADR-0042\n",
    }
    assert snap.scan(tree, []) == ["src/x.py: points at missing ADR-0002"]


def test_the_private_word_list_is_read_by_default_and_required(tmp_path: Path) -> None:
    # Release audit: without --deny-words the scan silently skipped the private word list.
    snap = _module()
    repo = _repo(tmp_path, {"README.md": "the zorvath saga\n"})
    assert snap.main(["--repo", str(repo)]) == 2  # no data/deny-words.txt
    (repo / "data").mkdir()
    (repo / "data/deny-words.txt").write_text("zorvath\n", encoding="utf-8")  # untracked, private
    assert snap.main(["--repo", str(repo)]) == 1  # found by default
    assert snap.main(["--repo", str(repo), "--no-deny-words"]) == 0


@pytest.mark.parametrize("old_hook", [[], ["--scan-only"]])  # copies in .git/hooks pass it
def test_every_committed_file_of_every_revision_is_checked(
    tmp_path: Path, old_hook: list[str]
) -> None:
    snap = _module()
    repo = _repo(tmp_path, {"README.md": "readme\n", "CONTRIBUTING.md": "the zorvath saga\n"})
    words = tmp_path / "words.txt"
    words.write_text("zorvath\n", encoding="utf-8")
    scan = [*old_hook, "--repo", str(repo), "--deny-words", str(words)]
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


def test_this_repo_is_clean() -> None:
    """Every committed file passes the scan (no key shapes, no databases, no dead links)."""
    if not (ROOT / ".git").exists():
        pytest.skip("source tarball, not a git checkout: nothing committed to scan")
    snap = _module()
    assert snap.scan(snap.committed_files(ROOT), []) == []
