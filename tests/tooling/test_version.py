"""One version for the Python package, the desktop app and their lockfiles (set_version.py)."""

import importlib.util
import json
import shutil
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

import yomiflow

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("set_version", ROOT / "scripts/set_version.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_every_file_in_this_repo_carries_the_same_version() -> None:
    sv = _module()
    found = sv.versions(ROOT)
    assert set(found) == set(sv.FILES)
    assert set(found.values()) == {yomiflow.__version__}, found


def _copy(tmp_path: Path) -> Path:
    for rel in _module().FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    return tmp_path


def test_set_version_rewrites_every_file_and_nothing_else(tmp_path: Path) -> None:
    sv = _module()
    root = _copy(tmp_path)
    before = {rel: (root / rel).read_text(encoding="utf-8") for rel in sv.FILES}
    sv.set_version(root, "1.2.3")
    assert set(sv.versions(root).values()) == {"1.2.3"}
    for rel, text in before.items():
        after = (root / rel).read_text(encoding="utf-8")
        changed = [
            (a, b) for a, b in zip(text.splitlines(), after.splitlines(), strict=True) if a != b
        ]
        assert len(changed) == 1, (rel, changed)  # only the version line, formatting kept


def test_a_release_tag_must_match_and_the_changelog_must_be_dated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sv = _module()
    root = _copy(tmp_path)
    ver = yomiflow.__version__
    changelog = root / "CHANGELOG.md"
    changelog.write_text(f"# Changelog\n\n## [{ver}] — 2026-12-20\n\n- First.\n", encoding="utf-8")
    assert sv.main(["--root", str(root), "--check", "--tag", f"v{ver}"]) == 0
    assert sv.main(["--root", str(root), "--check", "--tag", "v9.9.9"]) == 1
    assert "tag v9.9.9" in capsys.readouterr().err
    changelog.write_text(f"# Changelog\n\n## [Unreleased] — {ver}\n", encoding="utf-8")
    assert sv.main(["--root", str(root), "--check", "--tag", f"v{ver}"]) == 1
    assert "CHANGELOG.md" in capsys.readouterr().err


def test_the_repository_changelog_dates_its_version() -> None:
    assert _module().changelog_problem(ROOT, yomiflow.__version__) is None


def test_main_checks_and_rejects_a_bad_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sv = _module()
    root = _copy(tmp_path)
    assert sv.main(["--root", str(root), "--check"]) == 0
    with pytest.raises(SystemExit):
        sv.main(["--root", str(root), "v1.0"])
    pyproject = root / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace(
            f'version = "{yomiflow.__version__}"', 'version = "9.9.9"', 1
        ),
        encoding="utf-8",
    )
    assert sv.main(["--root", str(root), "--check"]) == 1
    assert "pyproject.toml: 9.9.9" in capsys.readouterr().err


def _changelog(root: Path, unreleased: str, *, base: str = "0.4.0") -> Path:
    """``root`` released as ``base``, with ``unreleased`` from line 5 of its changelog on."""
    _module().set_version(root, base)
    (root / "CHANGELOG.md").write_text(
        f"# Changelog\n\n## [Unreleased]\n\n{unreleased}\n"
        f"## [{base}] — 2026-12-25\n\n### Added\n- An old feature.\n",
        encoding="utf-8",
    )
    return root


def _suggest(root: Path, capsys: pytest.CaptureFixture[str], *, code: int = 0) -> dict[str, object]:
    assert _module().main(["--root", str(root), "--suggest", "--json"]) == code
    found = json.loads(capsys.readouterr().out)
    assert isinstance(found, dict)
    return found


@pytest.mark.parametrize(
    ("base", "unreleased", "expected", "impact"),
    [
        ("0.4.0", "### Fixed\n- A crash.\n", "0.4.1", "fix"),
        ("0.4.0", "### Security\n- A hole.\n", "0.4.1", "fix"),
        ("0.4.0", "### Changed\n- **Performance:** Faster search.\n", "0.4.1", "fix"),
        ("0.4.0", "### Changed\n- **Quality:** Fewer wrong names.\n", "0.4.1", "fix"),
        ("0.4.0", "### Changed\n- Another button.\n", "0.5.0", "feature"),
        ("0.4.0", "### Added\n- A sample book.\n", "0.5.0", "feature"),
        ("0.4.0", "### Added\n- **Performance:** A cache to turn on.\n", "0.5.0", "feature"),
        ("0.4.0", "### Deprecated\n- A flag.\n", "0.5.0", "feature"),
        ("0.4.0", "### Removed\n- A page.\n", "0.5.0", "feature"),
        ("0.4.7", "### Fixed\n- A crash.\n\n### Added\n- A page.\n", "0.5.0", "feature"),
        ("0.4.0", "### Fixed\n- **Breaking:** New exit code.\n", "0.5.0", "breaking"),
        (
            "0.4.0",
            "### Added\n- A page.\n\n### Removed\n- **Breaking:** A flag.\n",
            "0.5.0",
            "breaking",
        ),
        ("1.4.2", "### Fixed\n- **Breaking:** New exit code.\n", "2.0.0", "breaking"),
        ("1.4.2", "### Added\n- A page.\n", "1.5.0", "feature"),
        ("1.4.2", "### Changed\n- **Quality:** Fewer wrong names.\n", "1.4.3", "fix"),
    ],
)
def test_the_biggest_unreleased_change_decides_the_next_version(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    base: str,
    unreleased: str,
    expected: str,
    impact: str,
) -> None:
    found = _suggest(_changelog(_copy(tmp_path), unreleased, base=base), capsys)
    assert found["status"] == "release"
    assert (found["current"], found["next"], found["impact"]) == (base, expected, impact)


def test_nothing_unreleased_suggests_no_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _changelog(_copy(tmp_path), "")  # the feature of the last release does not count
    found = _suggest(root, capsys)
    assert (found["status"], found["next"], found["entries"]) == ("none", None, [])
    assert _module().main(["--root", str(root), "--suggest"]) == 0
    assert "No release" in capsys.readouterr().out


def test_the_suggestion_names_its_rule_and_the_lines_that_decided(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _changelog(
        _copy(tmp_path),
        "### Added\n- A sample book\n  to read first.\n\n### Fixed\n- A crash.\n",
    )
    found = _suggest(root, capsys)
    added = "A sample book to read first."
    assert found["entries"] == [
        {"line": 6, "category": "Added", "impact": "feature", "text": added},
        {"line": 10, "category": "Fixed", "impact": "fix", "text": "A crash."},
    ]
    assert _module().main(["--root", str(root), "--suggest"]) == 0
    decided, smaller = capsys.readouterr().out.split("Smaller changes")
    assert "0.5.0" in decided and str(found["reason"]) in decided
    assert f"CHANGELOG.md:6 Added: {added}" in decided
    assert "CHANGELOG.md:10 Fixed: A crash." in smaller


@pytest.mark.parametrize(
    ("unreleased", "problem"),
    [
        ("### Improved\n- Faster search.\n", "CHANGELOG.md:5"),  # not a known section
        ("### Fixed\n- A crash.\n ### Added\n- A page.\n", "CHANGELOG.md:7"),
        ("### Fixed\n- A crash.\n#### Details\n", "CHANGELOG.md:7"),
        ("- A crash.\n", "CHANGELOG.md:5"),  # in no section
        ("### Fixed\nA crash.\n", "CHANGELOG.md:6"),  # not a list entry
        ("### Fixed\n  A crash.\n", "CHANGELOG.md:6"),  # continues nothing
        ("### Fixed\n-\n", "CHANGELOG.md:6"),
        ("### Added\n\n### Fixed\n- A crash.\n", "CHANGELOG.md:5"),  # a forgotten entry?
        ("### Fixed\n- **Breaking:**\n", "CHANGELOG.md:6"),
        ("### Fixed\n- Breaking: exit code 3.\n", "CHANGELOG.md:6"),  # a marker, misspelt
        ("### Fixed\n- **BREAKING**: exit code 3.\n", "CHANGELOG.md:6"),
        ("### Changed\n- **performance:** Faster.\n", "CHANGELOG.md:6"),
        ("### Fixed\n- Exit codes.\n  - **Breaking:** 3 is new.\n", "CHANGELOG.md:6"),
        ("### Changed\n- **Quality:** **Breaking:** Names.\n", "CHANGELOG.md:6"),
        ("## [Unreleased]\n", "[Unreleased]"),
    ],
)
def test_an_unclear_changelog_is_left_to_a_person(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], unreleased: str, problem: str
) -> None:
    root = _changelog(_copy(tmp_path), unreleased)
    found = _suggest(root, capsys, code=1)
    assert (found["status"], found["next"]) == ("review", None)
    assert problem in str(found["problems"])
    assert _module().main(["--root", str(root), "--suggest"]) == 1
    out, err = capsys.readouterr()
    assert out == "" and problem in err


def test_a_half_made_release_gets_no_suggestion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sv = _module()
    root = _changelog(_copy(tmp_path), "### Added\n- A page.\n")
    changelog, pyproject = root / "CHANGELOG.md", root / "pyproject.toml"
    sv.set_version(root, "0.5.0")  # bumped, but the changelog is not dated yet
    assert "0.5.0" in str(_suggest(root, capsys, code=1)["problems"])
    sv.set_version(root, "0.4.0")
    dated = "## [Unreleased]\n\n## [0.5.0] — 2026-12-26\n"  # dated, but not bumped yet
    text = changelog.read_text(encoding="utf-8").replace("## [Unreleased]\n", dated)
    changelog.write_text(text, encoding="utf-8")
    assert "0.4.0" in str(_suggest(root, capsys, code=1)["problems"])
    changelog.unlink()
    assert "CHANGELOG.md" in str(_suggest(root, capsys, code=1)["problems"])
    text = pyproject.read_text(encoding="utf-8")
    pyproject.write_text(text.replace('"0.4.0"', '"9.9.9"', 1), encoding="utf-8")
    found = _suggest(root, capsys, code=1)
    assert found["current"] is None and "pyproject.toml: 9.9.9" in str(found["problems"])


def test_suggesting_changes_no_file_and_repeats_itself(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _changelog(_copy(tmp_path), "### Fixed\n- A crash.\n")

    def files() -> dict[Path, bytes]:
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = files()
    assert _suggest(root, capsys) == _suggest(root, capsys)
    assert files() == before


@pytest.mark.parametrize(
    "argv",
    [
        ["--suggest", "0.5.0"],
        ["--suggest", "--check"],
        ["--suggest", "--tag", "v0.5.0"],
        ["--check", "--json"],
        ["0.5.0", "--json"],
        [],
    ],
)
def test_suggest_does_not_mix_with_the_other_modes(tmp_path: Path, argv: list[str]) -> None:
    sv = _module()
    root = _copy(tmp_path)
    before = sv.versions(root)
    with pytest.raises(SystemExit) as stop:
        sv.main(["--root", str(root), *argv])
    assert stop.value.code == 2
    assert sv.versions(root) == before


def test_the_repository_changelog_can_be_read_for_a_suggestion() -> None:
    assert _module().suggest(ROOT).status != "review"
