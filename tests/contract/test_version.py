"""One version for the Python package, the desktop app and their lockfiles (set_version.py)."""

import importlib.util
import shutil
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

import yomiflow

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "set_version", ROOT / "desktop/scripts/set_version.py"
    )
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
