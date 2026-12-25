"""The release workflow and bundle config ship what INSTALL.md promises."""

import json
import re

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
WORKFLOW = (ROOT / ".github/workflows/desktop.yml").read_text(encoding="utf-8")


def _job(name: str) -> str:
    """The text of one top-level job of the desktop workflow."""
    m = re.search(rf"^  {name}:\n(.*?)(?=^  \w[\w-]*:\n|\Z)", WORKFLOW, re.M | re.S)
    assert m is not None, name
    return m.group(1)


def test_release_manifest_runs_on_the_python_it_is_written_for() -> None:
    # The script uses Python 3.14 syntax (PEP 758 `except A, B:`), and ubuntu-latest's
    # python3 is older: the release job died on a SyntaxError.
    calls = [ln for ln in _job("release").splitlines() if "release_manifest.py" in ln]
    assert calls and all("--python 3.14" in ln and "python3 " not in ln for ln in calls)
    assert "astral-sh/setup-uv@" in _job("release")


def test_release_checks_every_signature_before_the_draft() -> None:
    # The manifest step verifies each .sig against the updater key the app carries and fails
    # the job on a mismatch, so it must run with that key and before the draft is created.
    release = _job("release")
    step = release.split("- name: Checksums and updater manifest", 1)[1].split("- name:", 1)[0]
    assert "UPDATER_PUBKEY: ${{ vars.UPDATER_PUBKEY }}" in step
    assert "--with cryptography==" in step
    assert release.index("Checksums and updater manifest") < release.index("Create draft release")


def test_a_release_waits_for_the_whole_test_suite() -> None:
    # A tag on a commit whose tests failed (or never ran) still made a draft release.
    needs = re.search(r"needs: \[([^\]]*)\]", _job("release"))
    assert needs is not None and "tests" in [n.strip() for n in needs.group(1).split(",")]
    assert "uses: ./.github/workflows/tests.yml" in _job("tests")
    tests_wf = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    assert re.search(r"^  workflow_call:", tests_wf, re.M)
    # A called workflow may not ask for more than its caller grants.
    for scope in re.findall(r"^      (\w+: write)", tests_wf, re.M):
        assert scope in _job("tests")


def test_versions_and_the_tag_are_checked_before_building() -> None:
    check = WORKFLOW.index("set_version.py --check")
    assert check < WORKFLOW.index("Freeze sidecar") and '--tag "$TAG"' in WORKFLOW


def test_rust_is_pinned_and_the_lockfile_is_used() -> None:
    toolchain = (ROOT / "desktop/src-tauri/rust-toolchain.toml").read_text(encoding="utf-8")
    pinned = re.search(r'channel = "([\d.]+)"', toolchain)
    assert pinned is not None and f"toolchain: {pinned.group(1)}" in WORKFLOW
    assert "tauri build" in WORKFLOW and "-- --locked" in WORKFLOW


def test_the_frozen_sidecar_is_built_without_dev_tools() -> None:
    # Release audit: the build env held the dev group (pytest, mypy, ruff…), which PyInstaller
    # hooks and the third-party licence list could pick up. `uv run` re-syncs the default
    # groups unless told not to, so both the sync and the freeze say --no-dev.
    build = _job("build")
    lines = [ln.strip() for ln in build.splitlines()]
    sync = next(ln for ln in lines if "uv sync" in ln)
    freeze = next(ln for ln in lines if "desktop/sidecar/build.py" in ln)
    assert "--no-dev" in sync and "--group build" in sync
    assert "--no-dev" in freeze and "--group build" in freeze


def test_windows_portable_zip_carries_the_licenses() -> None:
    # The installers ship licenses/ (tauri.conf.json resources); the portable zip did not.
    windows = WORKFLOW.split("Windows)", 2)[2].split(";;", 1)[0]
    assert 'cp -r "$rel/licenses" "$stage/licenses"' in windows


def test_macos_app_is_at_least_ad_hoc_signed() -> None:
    # With no identity the .app was not signed at all; Apple Silicon then calls the
    # download "damaged" instead of offering Open Anyway (docs/INSTALL.md).
    conf = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert conf["bundle"]["macOS"]["signingIdentity"] == "-"


def test_desktop_workflow_runs_rust_shell_tests_before_building_installers() -> None:
    build = _job("build")
    assert "cargo test --manifest-path desktop/src-tauri/Cargo.toml --locked" in build
    assert build.index("cargo test") < build.index("Build installers")
    tests_wf = (ROOT / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    toolchain = (ROOT / "desktop/src-tauri/rust-toolchain.toml").read_text(encoding="utf-8")
    pinned = re.search(r'channel = "([\d.]+)"', toolchain)
    assert pinned is not None and f"toolchain: {pinned.group(1)}" in tests_wf
    assert "cargo test --manifest-path desktop/src-tauri/Cargo.toml --locked" in tests_wf


def _step(job: str, name: str) -> str:
    step = _job(job).split(f"- name: {name}", 1)[1]
    return re.split(r"^      - ", step, maxsplit=1, flags=re.M)[0]


def test_only_a_pushed_tag_makes_a_draft_and_nothing_publishes_it() -> None:
    triggers = WORKFLOW.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
    assert re.findall(r"^  (\w+):", triggers, re.M) == ["workflow_dispatch", "push"]
    assert 'tags: ["v*"]' in triggers and "branches" not in triggers
    tag_only = "    if: github.event_name == 'push' && startsWith(github.ref, 'refs/tags/v')\n"
    assert tag_only in _job("release") and tag_only in _job("tests")
    # Every other job may only read, so a test build cannot touch a release.
    assert WORKFLOW.count("contents: write") == _job("release").count("contents: write") == 1
    assert WORKFLOW.count("gh release") == 1 and "--draft" in _step("release", "Create draft")


def test_a_test_build_says_which_commit_and_run_it_came_from() -> None:
    # Two test builds of one version were both `yomiflow-Linux-X64`: a report could not say
    # which commit it was about.
    label = _step("build", "Label a test build")
    assert "if: github.event_name != 'push'" in label
    for part in ("tauri.conf.json", "GITHUB_SHA::7", "GITHUB_RUN_ID", "PREVIEW.txt"):
        assert part in label
    build = _job("build")
    assert build.index("Name the release files") < build.index("Label a test build")
    assert build.index("Label a test build") < build.index("name: yomiflow-")
    # The app's own version stays what the files say: a label is not a version.
    assert "set_version.py" not in label


def test_artifact_names_do_not_collide_and_reach_the_draft() -> None:
    names = re.findall(
        r"uses: actions/upload-artifact@.*?\n          name: (\S.*?)\n", WORKFLOW, re.S
    )
    assert names == [
        "lgpl-manifest-${{ runner.arch }}",
        "yomiflow-${{ steps.label.outputs.prefix }}${{ runner.os }}-${{ runner.arch }}",
        "yomiflow-lgpl-sources",
    ]
    # Empty on a tag, so the draft gets the names it always had.
    assert re.search(r"^          pattern: yomiflow-\*", _job("release"), re.M)
    assert re.search(r"^          pattern: lgpl-manifest-\*", _job("lgpl-sources"), re.M)
    runners = re.search(r"inputs\.os \|\| '(\[.*?\])'", _job("build"))
    assert runners is not None and len(set(json.loads(runners.group(1)))) == 6
