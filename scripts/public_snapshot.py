"""Scan committed files for what must never be public (ADR-0015).

Run: ``uv run python scripts/public_snapshot.py [--rev SHA…] [--deny-words FILE]``
(the word list defaults to ``data/deny-words.txt`` and is required unless ``--no-deny-words``)

Every committed file of each commit (default ``HEAD``) is searched for key-shaped strings,
forbidden file types, links to docs that are not in the tree and words from a private list (e.g.
character names of copyrighted books, kept in the gitignored ``data/``). Any finding → exit 1.
``scripts/pre-push`` runs it on every commit a push would publish (install: copy it to
``.git/hooks/pre-push``).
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
# Repo-relative doc paths and ADR numbers named anywhere: each must exist, or a reader of the docs
# or the code comments hits a 404.
DOC_REF = re.compile(r"(?<![\w/.-])(docs/[\w/.-]+\.md)")
ADR_REF = re.compile(r"\bADR-(\d{4})\b")
# These name missing docs on purpose (the script itself up to 0.6.2, whose commits are scanned too).
SELF = ("scripts/public_snapshot.py", "tests/tooling/test_public_snapshot.py")


def committed_files(repo: Path, rev: str = "HEAD") -> dict[str, bytes]:
    """Every regular file of ``rev``, path → content."""
    raw = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", rev],
        check=True,
        capture_output=True,
    ).stdout
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        for member in tar.getmembers():
            if member.isfile() and (handle := tar.extractfile(member)) is not None:
                files[member.name] = handle.read()
    return files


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
                problems.append(f"{path}: points at missing {ref}")
        for num in sorted(set(ADR_REF.findall(text)) - adrs):
            problems.append(f"{path}: points at missing ADR-{num}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    # The only thing it does now; copies of the hook in .git/hooks still pass it.
    parser.add_argument("--scan-only", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--rev", action="append", help="a commit to scan (repeatable; default HEAD)"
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
    found = [
        f"{rev[:12]} {problem}"
        for rev in args.rev or ["HEAD"]
        for problem in scan(committed_files(args.repo, rev), words)
    ]
    for problem in found:
        print(f"BLOCKER {problem}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    raise SystemExit(main())
