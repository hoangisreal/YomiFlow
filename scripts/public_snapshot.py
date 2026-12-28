"""Build the clean tree for the public repo (ADR-0015).

Run: ``uv run python scripts/public_snapshot.py <empty-dest-dir> [--deny-words FILE]``
(the word list defaults to ``data/deny-words.txt`` and is required unless ``--no-deny-words``)

Only *committed* files are used (``git archive HEAD``): untracked secrets (``.env``) and work in
progress cannot leak. Files pass an allow-list, then ``public/`` is laid over the root (files
that belong only to the public repo: CONTRIBUTING, issue templates). Last, the tree is scanned
for key-shaped strings, forbidden file types and, with ``--deny-words``, words from a private
list (e.g. character names of copyrighted books, kept in the gitignored ``data/``). Any finding
→ exit 1; the tree is left in place for inspection but must not be pushed.

In the public repo itself there is no allow-list left to apply: ``--scan-only [--rev SHA…]``
writes nothing and scans every committed file of each commit. ``scripts/pre-push``
runs it on every commit a push would publish (install: copy it to ``.git/hooks/pre-push``).
"""

from __future__ import annotations

import argparse
import io
import re
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
OVERLAY = "public/"

# Prefixes (directories end with "/") and exact files that go public.
ALLOW = (
    "src/",
    "tests/",
    "desktop/app/",
    "desktop/src-tauri/",
    "desktop/sidecar/",
    "desktop/licenses/",  # third_party_licenses.py reads it
    "desktop/scripts/openapi.py",
    "desktop/scripts/smoke.py",
    "desktop/scripts/e2e_server.py",
    "desktop/scripts/release_manifest.py",  # the desktop workflow's release job runs it
    "desktop/scripts/third_party_licenses.py",  # the desktop workflow runs it before bundling
    "desktop/scripts/lgpl_sources.py",  # the desktop workflow attaches LGPL sources with it
    "desktop/scripts/readme_demo_server.py",  # e2e/readme-shots.spec.ts draws docs/images/ with it
    "scripts/support_status.py",  # docs/SUPPORT.md: which lines need a new run
    "scripts/set_version.py",  # AGENTS.md: the only way to change the version
    # tests/tooling/test_public_snapshot.py ships with tests/ and loads this script by path.
    "scripts/public_snapshot.py",
    "scripts/pre-push",  # the maintainer's hook around `--scan-only` (ADR-0015)
    "desktop/package.json",
    "desktop/pnpm-lock.yaml",
    ".github/workflows/",
    "bench/README.md",
    "bench/run_bench.py",
    "bench/blind_pack.py",
    "bench/story_bench.py",
    "bench/stories/",  # written for this project, no book text
    # Contributor/agent context (ADR-0015): the agent guides, architecture and the ADRs. The guides
    # under src/, tests/ and desktop/app*/ come with those prefixes.
    "AGENTS.md",
    "CLAUDE.md",
    "scripts/AGENTS.md",
    "scripts/CLAUDE.md",
    "desktop/AGENTS.md",
    "desktop/CLAUDE.md",
    "docs/ARCHITECTURE.md",
    "docs/adr/",
    "docs/BENCHMARK.md",
    "docs/CLI.md",
    "docs/DEVELOPING.md",
    "docs/INSTALL.md",
    "docs/LOCAL-MODELS.md",
    "docs/MAINTAINING.md",
    "docs/SUPPORT.md",
    "docs/agents/SKILL.md",
    "README.md",
    "README.en.md",
    "docs/images/",  # what README.md shows
    "LICENSE",
    "SECURITY.md",
    "PRIVACY.md",
    "CHANGELOG.md",
    "THIRD_PARTY_NOTICES.md",
    "config.example.toml",
    ".env.example",
    ".gitignore",
    ".python-version",
    "pyproject.toml",
    "uv.lock",
)
# Never public (maintainer notes, private research, built output). A DENY entry is a plain prefix;
# on overlap the longer (more specific) of the matching ALLOW and DENY entries decides.
DENY = (
    ".claude/",
    "docs/handoffs/",
    "docs/TASKS.md",
    "research/",
    "data/",
    "bench/out/",
)
FORBIDDEN_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".mobi", ".azw3", ".pem", ".key")
SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{20,}"),  # OpenAI/DeepSeek/Anthropic style
    re.compile(r"AIza[0-9A-Za-z_-]{35}"),  # Google API key
    re.compile(r"gh[pousr]_[A-Za-z0-9]{36,}"),  # GitHub tokens
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"xox[abpr]-[A-Za-z0-9-]{10,}"),  # Slack
)
# Test doubles say so in the value ("sk-test-0123…"); real vendor keys never do.
FAKE_MARKER = re.compile(r"test|example|dummy|fake", re.IGNORECASE)
# Repo-relative doc paths and ADR numbers named anywhere: each must ship, or a public reader of
# the docs or the code comments hits a 404.
DOC_REF = re.compile(r"(?<![\w/.-])(docs/[\w/.-]+\.md)")
ADR_REF = re.compile(r"\bADR-(\d{4})\b")
# These two name private paths on purpose (what to keep out, and the tests of that).
SELF = ("scripts/public_snapshot.py", "tests/tooling/test_public_snapshot.py")


def _longest(path: str, entries: tuple[str, ...], *, prefix_only_dirs: bool) -> int:
    """Length of the longest entry matching ``path`` (0 = none)."""
    best = 0
    for entry in entries:
        if prefix_only_dirs and not entry.endswith("/"):
            hit = path == entry
        else:
            hit = path == entry.rstrip("/") or path.startswith(entry)
        best = max(best, len(entry) if hit else 0)
    return best


def allowed(path: str) -> bool:
    if path.startswith(OVERLAY):
        return False  # laid over the root separately
    # Most specific wins, so a private path can sit inside a public folder and the other way round.
    # Ties go to DENY.
    allow = _longest(path, ALLOW, prefix_only_dirs=True)
    return allow > _longest(path, DENY, prefix_only_dirs=False)


def committed_files(
    repo: Path, rev: str = "HEAD", executable: set[str] | None = None
) -> dict[str, bytes]:
    """Every regular file of ``rev``, path → content; ``executable`` collects the paths
    committed with the x bit (the pre-push hook must stay runnable in the public tree)."""
    raw = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", rev],
        check=True,
        capture_output=True,
    ).stdout
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            handle = tar.extractfile(member)
            if handle is not None:
                files[member.name] = handle.read()
                if executable is not None and member.mode & 0o111:
                    executable.add(member.name.removeprefix(OVERLAY))
    return files


def select(files: dict[str, bytes]) -> dict[str, bytes]:
    """Allowed files plus the overlay at the root (the overlay wins on a clash)."""
    tree = {p: data for p, data in files.items() if allowed(p)}
    for path, data in files.items():
        if path.startswith(OVERLAY):
            tree[path.removeprefix(OVERLAY)] = data
    return tree


def scan(tree: dict[str, bytes], deny_words: list[str]) -> list[str]:
    """Problems that block publishing: ``path: reason`` (the matched secret is not echoed)."""
    problems: list[str] = []
    # Whole words, any run of whitespace inside a phrase: a short name ("Ren") must not flag
    # every "current" in the tree, and a line break inside a two-word title must not hide it.
    words = [
        re.compile(r"(?<!\w)" + r"\s+".join(map(re.escape, w.split())) + r"(?!\w)", re.IGNORECASE)
        for w in deny_words
        if w.strip()
    ]
    adrs = {PurePosixPath(p).name[:4] for p in tree if p.startswith("docs/adr/0")}
    for path, data in sorted(tree.items()):
        suffix = PurePosixPath(path).suffix.lower()
        if suffix in FORBIDDEN_SUFFIXES:
            problems.append(f"{path}: forbidden file type {suffix}")
        if suffix == ".epub" and not path.startswith("tests/fixtures/"):
            problems.append(f"{path}: EPUB outside tests/fixtures")
        text = data.decode("utf-8", errors="ignore")
        for pattern in SECRET_PATTERNS:
            if any(not FAKE_MARKER.search(m.group()) for m in pattern.finditer(text)):
                problems.append(f"{path}: looks like a secret ({pattern.pattern[:12]}…)")
        problems.extend(f"{path}: contains a denied word" for w in words if w.search(text))
        if path in SELF:
            continue
        for ref in sorted(set(DOC_REF.findall(text))):
            if ref not in tree:
                problems.append(f"{path}: points at missing {ref} (not public)")
        for num in sorted(set(ADR_REF.findall(text)) - adrs):
            problems.append(f"{path}: points at missing ADR-{num}")
    return problems


def write(tree: dict[str, bytes], dest: Path, executable: frozenset[str] = frozenset()) -> None:
    for path, data in tree.items():
        target = dest / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        if path in executable:
            target.chmod(target.stat().st_mode | 0o111)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("dest", type=Path, nargs="?")
    parser.add_argument(
        "--scan-only",
        action="store_true",
        help="write nothing; scan every committed file (no allow-list), as in the public repo",
    )
    parser.add_argument(
        "--rev",
        action="append",
        help="with --scan-only: a commit to scan (repeatable; default HEAD)",
    )
    parser.add_argument(
        "--deny-words",
        type=Path,
        help="one private word per line (default: <repo>/data/deny-words.txt, required)",
    )
    parser.add_argument(
        "--no-deny-words", action="store_true", help="scan without the private word list"
    )
    parser.add_argument("--repo", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    dest: Path | None = args.dest
    if dest is None and not args.scan_only:
        print("a destination folder is required (or --scan-only)", file=sys.stderr)
        return 2
    if dest is not None and dest.exists() and any(dest.iterdir()):
        print(f"{dest} is not empty", file=sys.stderr)
        return 2
    words: list[str] = []
    if not args.no_deny_words:
        # Without the list a private name would pass the scan unseen (release audit): stop.
        deny: Path = args.deny_words or args.repo / "data" / "deny-words.txt"
        if not deny.is_file():
            print(
                f"no private word list at {deny}: pass --deny-words FILE "
                "(or --no-deny-words to scan without one)",
                file=sys.stderr,
            )
            return 2
        words = deny.read_text(encoding="utf-8").splitlines()
    if args.scan_only:
        # Once development happens in the public repo there is no allow-list between a commit
        # and the world: every file of every pushed commit is checked (pre-push hook).
        found = [
            f"{rev[:12]} {problem}"
            for rev in args.rev or ["HEAD"]
            for problem in scan(committed_files(args.repo, rev), words)
        ]
        for problem in found:
            print(f"BLOCKER {problem}", file=sys.stderr)
        return 1 if found else 0
    assert dest is not None
    executable: set[str] = set()
    tree = select(committed_files(args.repo, executable=executable))
    write(tree, dest, frozenset(executable))
    problems = scan(tree, words)
    print(f"wrote {len(tree)} files to {dest}")
    for problem in problems:
        print(f"BLOCKER {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
