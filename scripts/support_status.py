"""Whether the "official" lines of docs/SUPPORT.md still have their proof.

A line is official with automated tests and a dated run for real. That run stops counting once a
file the line depends on has changed since the commit it was made on; a change elsewhere (a text, a
document, another provider) leaves it alone. Reads the table and git, writes nothing::

    uv run python scripts/support_status.py  # exit 1: an official line has no proof or an old one
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = "docs/SUPPORT.md"
OFFICIAL, EXPERIMENTAL = "Chính thức", "Thử nghiệm"
COLUMNS = 6  # what, level, real run, automated tests, code it depends on, limits
RUN = re.compile(r"(\d{4}-\d{2}-\d{2}) · v(\d+\.\d+\.\d+) · `([0-9a-f]{7,40})`")
CODE = re.compile(r"`([^`]+)`")
# The app's own version in tauri.conf.json and the Cargo files: a release is not a change of code.
VERSION_LINE = r'^(  "version": |version = )"[0-9.]+"'


@dataclass(frozen=True)
class Row:
    name: str
    level: str
    run: str
    tests: tuple[str, ...]
    paths: tuple[str, ...]

    @property
    def commit(self) -> str | None:
        """The commit the run for real was made on; None without a dated run."""
        found = RUN.search(self.run)
        return found[3] if found else None


def rows(text: str) -> list[Row]:
    """The lines of every table with a level; other tables and prose are not looked at."""
    out = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == COLUMNS and set(cells[0]) - set("-: "):
            name, level, run, tests, paths, _limits = cells
            if level != "Mức":
                found = tuple(CODE.findall(tests)), tuple(CODE.findall(paths))
                out.append(Row(name.strip("*"), level, run, *found))
    return out


def changed(repo: Path, row: Row) -> list[str]:
    """The files the line depends on that changed since its run. ValueError: git cannot tell."""
    compare = ["diff", "--name-only", f"-I{VERSION_LINE}", f"{row.commit}..HEAD"]
    done = subprocess.run(
        ["git", "-C", str(repo), *compare, "--", *row.paths],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    if done.returncode:
        raise ValueError(done.stderr.strip() or "git diff failed")
    return done.stdout.splitlines()


def problem(repo: Path, row: Row) -> str | None:
    """Why the line may not call itself official now; None when it may, or does not."""
    if row.level != OFFICIAL:
        return None if row.level == EXPERIMENTAL else f"unknown level {row.level!r}"
    if row.commit is None:
        return "no dated run for real (YYYY-MM-DD · vX.Y.Z · `commit`)"
    if not row.tests or not row.paths:
        return "names no automated test, or no code it depends on"
    try:
        files = changed(repo, row)
    except ValueError as err:
        return f"cannot compare with {row.commit}: {err}"
    return f"run it again, changed since {row.commit}: {', '.join(files)}" if files else None


def main() -> int:
    table = rows((ROOT / DOC).read_text(encoding="utf-8"))
    bad = 0
    for row in table:
        if found := problem(ROOT, row):
            bad += 1
            print(f"{row.name}: {found}")
    official = sum(r.level == OFFICIAL for r in table)
    print(f"{len(table)} lines, {official} official, {bad} to look at")
    return 1 if bad or not table else 0


if __name__ == "__main__":
    raise SystemExit(main())
