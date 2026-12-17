"""Set (or check) the one version shared by the Python package, the desktop app and lockfiles.

    uv run python desktop/scripts/set_version.py 0.2.0    # rewrite every file below
    uv run python desktop/scripts/set_version.py --check  # exit 1 when they disagree

Only plain ``X.Y.Z``: Python (PEP 440) and Cargo/npm (semver) spell pre-releases differently,
so a ``-beta.1`` would not round-trip through ``uv lock``. Regenerate the OpenAPI snapshot
afterwards (it embeds the version; see AGENTS.md).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Group 1 of each pattern is the version; only that span is rewritten, so formatting stays.
FILES: dict[str, re.Pattern[str]] = {
    "pyproject.toml": re.compile(r'(?ms)^\[project\]$.*?^version = "([^"]+)"'),
    "src/yomiflow/__init__.py": re.compile(r'(?m)^__version__ = "([^"]+)"'),
    "uv.lock": re.compile(r'(?m)^name = "yomiflow"\nversion = "([^"]+)"'),
    "desktop/package.json": re.compile(r'(?m)^  "version": "([^"]+)"'),
    "desktop/app/package.json": re.compile(r'(?m)^  "version": "([^"]+)"'),
    "desktop/src-tauri/tauri.conf.json": re.compile(r'(?m)^  "version": "([^"]+)"'),
    "desktop/src-tauri/Cargo.toml": re.compile(r'(?ms)^\[package\]$.*?^version = "([^"]+)"'),
    "desktop/src-tauri/Cargo.lock": re.compile(
        r'(?m)^name = "yomiflow-desktop"\nversion = "([^"]+)"'
    ),
}
VERSION = re.compile(r"\d+\.\d+\.\d+")


def _match(root: Path, rel: str) -> tuple[str, re.Match[str]]:
    text = (root / rel).read_text(encoding="utf-8")
    m = FILES[rel].search(text)
    if m is None:
        raise SystemExit(f"{rel}: no version found")
    return text, m


def versions(root: Path) -> dict[str, str]:
    """The version each file carries, by path relative to ``root``."""
    return {rel: _match(root, rel)[1].group(1) for rel in FILES}


def set_version(root: Path, version: str) -> None:
    for rel in FILES:
        text, m = _match(root, rel)
        new = text[: m.start(1)] + version + text[m.end(1) :]
        (root / rel).write_text(new, encoding="utf-8")


def changelog_problem(root: Path, version: str) -> str | None:
    """Why CHANGELOG.md is not ready to release ``version`` (no dated heading), or None."""
    heading = re.compile(rf"(?m)^## \[{re.escape(version)}\] — \d{{4}}-\d{{2}}-\d{{2}}\b")
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError as err:
        return f"CHANGELOG.md: {err.strerror or err}"
    if heading.search(text) is None:
        return f"CHANGELOG.md: no '## [{version}] — YYYY-MM-DD' heading"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", nargs="?", help="new version, X.Y.Z")
    parser.add_argument("--check", action="store_true", help="only report disagreements")
    parser.add_argument(
        "--tag",
        help="with --check: the release tag (vX.Y.Z) must name this version, and CHANGELOG.md "
        "must date it; CI runs this before building",
    )
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.check == (args.version is not None):
        parser.error("give either a version or --check")
    if args.version is not None:
        if not VERSION.fullmatch(args.version):
            parser.error(f"{args.version!r} is not X.Y.Z")
        set_version(args.root, args.version)
    found = versions(args.root)
    if len(set(found.values())) > 1:
        for rel, ver in found.items():
            print(f"{rel}: {ver}", file=sys.stderr)
        return 1
    version = next(iter(found.values()))
    if args.tag:
        problems = [] if args.tag == f"v{version}" else [f"tag {args.tag} is not v{version}"]
        problems += [p for p in [changelog_problem(args.root, version)] if p]
        for problem in problems:
            print(problem, file=sys.stderr)
        if problems:
            return 1
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
