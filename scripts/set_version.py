"""Set, check or suggest the one version of the Python package, the desktop app and lockfiles.

    uv run python scripts/set_version.py 0.2.0      # rewrite every file below
    uv run python scripts/set_version.py --check    # exit 1 when they disagree
    uv run python scripts/set_version.py --suggest  # which number comes next, and why

Only plain ``X.Y.Z``: Python (PEP 440) and Cargo/npm (semver) spell pre-releases differently,
so a ``-beta.1`` would not round-trip through ``uv lock``. Regenerate the OpenAPI snapshot
afterwards (it embeds the version; see AGENTS.md).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import textwrap
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parents[1]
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

# "Version numbers" in CONTRIBUTING.md, biggest first: what a change means to the reader.
IMPACTS = {
    "breaking": "a break of the promise is a minor version before 1.0 and a major one after",
    "feature": "something new, different or gone is a minor version, however small",
    "fix": "fixes, and faster or better results with nothing to learn, are a patch",
}
CATEGORIES = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
_UNRELEASED = "## [Unreleased]"
_MARKER = re.compile(r"\*\*(Breaking|Performance|Quality):\*\* +(?=\S)")
# Meant as a marker but not written as one, or a break hidden inside an entry: reading past it
# would suggest too small a version.
_BAD_MARKER = re.compile(
    r"[*_ ]*(breaking( changes?)?|performance|quality)[*_ ]*:|.*\*\*breaking", re.IGNORECASE
)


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


def _dated_heading(version: str) -> re.Pattern[str]:
    return re.compile(rf"(?m)^## \[{re.escape(version)}\] — \d{{4}}-\d{{2}}-\d{{2}}\b")


def changelog_problem(root: Path, version: str) -> str | None:
    """Why CHANGELOG.md is not ready to release ``version`` (no dated heading), or None."""
    heading = _dated_heading(version)
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError as err:
        return f"CHANGELOG.md: {err.strerror or err}"
    if heading.search(text) is None:
        return f"CHANGELOG.md: no '## [{version}] — YYYY-MM-DD' heading"
    return None


class Entry(NamedTuple):
    line: int
    category: str
    impact: str  # a key of IMPACTS
    text: str


class Suggestion(NamedTuple):
    status: str  # "release", "none" (nothing unreleased) or "review" (a person has to look)
    current: str | None
    next: str | None = None
    impact: str | None = None
    reason: str | None = None
    entries: Sequence[Entry] = ()
    problems: Sequence[str] = ()


def _impact(category: str, text: str) -> str:
    marker = _MARKER.match(text)
    if marker and marker[1] == "Breaking":
        return "breaking"
    if category in ("Fixed", "Security") or (category == "Changed" and marker):
        return "fix"
    return "feature"


def _unreleased(text: str, current: str) -> tuple[list[Entry], list[str]]:
    """The entries under [Unreleased], and whatever there cannot be read for certain."""
    lines = text.split("\n")
    heads = [i for i, line in enumerate(lines) if line.startswith("## ")]
    titles = [lines[i].rstrip() for i in heads]
    if titles[:1] != [_UNRELEASED] or titles.count(_UNRELEASED) > 1:
        return [], [f"CHANGELOG.md: '{_UNRELEASED}' must be there once, above every release"]
    if len(titles) < 2 or not _dated_heading(current).match(titles[1]):
        return [], [
            f"CHANGELOG.md: the release below [Unreleased] is not '## [{current}] — YYYY-MM-DD', "
            "the version in the files: a release is half made, or the heading is misspelt"
        ]
    problems: list[str] = []
    categories: dict[int, str] = {}  # by the line of the heading
    found: list[tuple[int, int, str]] = []  # line, line of its heading, text
    head = 0
    for n, raw in enumerate(lines[heads[0] + 1 : heads[1]], heads[0] + 2):
        line = raw.strip()
        if re.match(r"#{1,6}(\s|$)", line):
            head = n
            categories[head] = raw.rstrip().removeprefix("### ")
            if categories[head] not in CATEGORIES:
                problems.append(
                    f"CHANGELOG.md:{n}: {line!r} is not '### ' + {', '.join(CATEGORIES)}"
                )
        elif raw.rstrip() == "-" or raw.startswith("- "):
            if not head:
                problems.append(f"CHANGELOG.md:{n}: an entry in no category")
            found.append((n, head, line[1:].strip()))
        elif line and found and found[-1][1] == head and raw.startswith(("  ", "\t")):
            found[-1] = (*found[-1][:2], f"{found[-1][2]} {line}")
        elif line:
            problems.append(f"CHANGELOG.md:{n}: neither a category, a '- ' entry nor its next line")
    for n in sorted(categories.keys() - {head for _, head, _ in found}):
        problems.append(f"CHANGELOG.md:{n}: {categories[n]} has no entry")
    entries = []
    for n, head, entry in found:
        category, marker = categories.get(head, ""), _MARKER.match(entry)
        entries.append(Entry(n, category, _impact(category, entry), entry))
        if not entry:
            problems.append(f"CHANGELOG.md:{n}: an empty entry")
        elif _BAD_MARKER.match(entry, marker.end() if marker else 0):
            problems.append(
                f"CHANGELOG.md:{n}: an entry has one marker, at its start and followed by text: "
                "'**Breaking:** ', '**Performance:** ' or '**Quality:** '"
            )
    return entries, problems


def suggest(root: Path) -> Suggestion:
    """The version after the current one, read off [Unreleased] in CHANGELOG.md. Writes nothing."""
    found = versions(root)
    if len(set(found.values())) > 1:
        return Suggestion("review", None, problems=[f"{rel}: {v}" for rel, v in found.items()])
    current = next(iter(found.values()))
    try:
        text = (root / "CHANGELOG.md").read_text(encoding="utf-8")
    except OSError as err:
        return Suggestion("review", current, problems=[f"CHANGELOG.md: {err.strerror or err}"])
    entries, problems = _unreleased(text, current)
    if problems:
        return Suggestion("review", current, entries=entries, problems=problems)
    if not entries:
        return Suggestion("none", current, reason="nothing is under [Unreleased]")
    impact = next(i for i in IMPACTS if any(e.impact == i for e in entries))
    major, minor, patch = map(int, current.split("."))
    if impact == "fix":
        version = f"{major}.{minor}.{patch + 1}"
    elif impact == "breaking" and major > 0:
        version = f"{major + 1}.0.0"
    else:
        version = f"{major}.{minor + 1}.0"
    return Suggestion("release", current, version, impact, IMPACTS[impact], entries)


def _print_suggestion(found: Suggestion) -> None:
    if found.status == "review":
        print("No suggestion, a person has to look at this first:", file=sys.stderr)
        for problem in found.problems:
            print(f"  {problem}", file=sys.stderr)
        return
    if found.status == "none":
        print(f"No release after {found.current}: {found.reason}.")
        return

    def show(entries: Sequence[Entry]) -> None:
        for e in entries:
            print(f"  CHANGELOG.md:{e.line} {e.category}: {textwrap.shorten(e.text, 90)}")

    print(f"{found.next} after {found.current}: {found.reason}.")
    show([e for e in found.entries if e.impact == found.impact])
    if smaller := [e for e in found.entries if e.impact != found.impact]:
        print("Smaller changes, which do not decide:")
        show(smaller)
    print("Only a suggestion: nothing was changed, and the maintainer decides.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("version", nargs="?", help="new version, X.Y.Z")
    parser.add_argument("--check", action="store_true", help="only report disagreements")
    parser.add_argument(
        "--suggest",
        action="store_true",
        help="say which version comes next and why, from [Unreleased] in CHANGELOG.md; writes "
        "nothing, exit 1 when a person has to look at it first",
    )
    parser.add_argument("--json", action="store_true", help="with --suggest: print it as JSON")
    parser.add_argument(
        "--tag",
        help="with --check: the release tag (vX.Y.Z) must name this version, and CHANGELOG.md "
        "must date it; CI runs this before building",
    )
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if [args.version is not None, args.check, args.suggest].count(True) != 1:
        parser.error("give one of: a version, --check, --suggest")
    if args.json and not args.suggest:
        parser.error("--json goes with --suggest")
    if args.suggest:
        if args.tag:
            parser.error("--tag goes with --check")
        suggestion = suggest(args.root)
        if args.json:
            entries = [e._asdict() for e in suggestion.entries]
            print(json.dumps(suggestion._asdict() | {"entries": entries}, indent=2))
        else:
            _print_suggestion(suggestion)
        return 1 if suggestion.status == "review" else 0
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
