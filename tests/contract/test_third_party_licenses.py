"""The licence file installers ship for everything they bundle (third_party_licenses.py)."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "third_party_licenses", ROOT / "desktop/scripts/third_party_licenses.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod  # dataclasses resolve annotations through the module
    spec.loader.exec_module(mod)
    return mod


def _package(folder: Path, **files: str) -> Path:
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / name.replace("_", ".")).write_text(text, encoding="utf-8")
    return folder


def test_licence_files_are_the_top_level_licence_and_notice_files(tmp_path: Path) -> None:
    lic = _module()
    pkg = _package(
        tmp_path / "pkg",
        LICENSE="MIT text",
        COPYING_txt="GPL text",
        NOTICE="notice",
        license_js="code, not a licence",
        README_md="readme",
    )
    (pkg / "src").mkdir()
    (pkg / "src" / "LICENSE").write_text("nested", encoding="utf-8")
    assert lic.licence_files(pkg) == ("GPL text", "MIT text", "notice")


def test_python_components_cover_installed_runtime_packages_only() -> None:
    lic = _module()
    found = {c.name: c for c in lic.python_components(["pydantic", "surely-not-installed-xyz"])}
    assert set(found) == {"pydantic"}
    assert found["pydantic"].licence == "MIT" and found["pydantic"].texts


def test_runtime_names_come_from_uv_export_without_markers() -> None:
    lic = _module()
    export = "# header\nfastapi==0.1.0\njeepney==0.9.0 ; sys_platform == 'linux'\n    # via x\n"
    assert lic.names_from_export(export) == ["fastapi", "jeepney"]


def test_pnpm_listing_resolves_pnpm_executable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lic = _module()
    seen: list[tuple[list[str], str | None]] = []

    def fake_run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append((cmd, kwargs.get("encoding")))
        return subprocess.CompletedProcess(cmd, 0, stdout='{"MIT": []}', stderr="")

    monkeypatch.setattr(lic.subprocess, "run", fake_run)
    monkeypatch.setattr(lic.shutil, "which", lambda name: r"C:\pnpm\pnpm.cmd")
    assert lic.pnpm_listing(tmp_path) == {"MIT": []}
    assert seen[-1][0][0] == r"C:\pnpm\pnpm.cmd"
    assert seen[-1][1] == "utf-8"

    monkeypatch.setattr(lic.shutil, "which", lambda name: None)
    assert lic.pnpm_listing(tmp_path) == {"MIT": []}
    assert seen[-1][0][0] == "pnpm"
    assert seen[-1][1] == "utf-8"


def test_js_components_read_each_package_folder(tmp_path: Path) -> None:
    lic = _module()
    a = _package(tmp_path / "a", LICENSE="A licence")
    b = _package(tmp_path / "b", LICENCE_md="B licence")
    listing: dict[str, Any] = {
        "MIT": [{"name": "a", "versions": ["1.0.0"], "paths": [str(a)], "license": "MIT"}],
        "Unlicense": [
            {"name": "b", "versions": ["2.0.0"], "paths": [str(b)], "license": "Unlicense"}
        ],
    }
    got = [(c.name, c.version, c.licence, c.texts) for c in lic.js_components(listing)]
    assert got == [
        ("a", "1.0.0", "MIT", ("A licence",)),
        ("b", "2.0.0", "Unlicense", ("B licence",)),
    ]


def test_rust_components_follow_normal_dependencies_of_the_shell(tmp_path: Path) -> None:
    lic = _module()

    def pkg(name: str, licence: str | None = "MIT", **files: str) -> dict[str, Any]:
        folder = _package(tmp_path / name, **files)
        return {
            "id": name,
            "name": name,
            "version": "1.0.0",
            "license": licence,
            "license_file": None,
            "manifest_path": str(folder / "Cargo.toml"),
        }

    def dep(name: str, kind: str | None) -> dict[str, Any]:
        return {"pkg": name, "dep_kinds": [{"kind": kind, "target": None}]}

    metadata = {
        "packages": [
            pkg("shell"),
            pkg("linked", LICENSE_MIT="linked"),
            pkg("deep", "Apache-2.0", LICENSE_APACHE="deep"),
            pkg("buildonly", LICENSE="b"),
            pkg("testonly", LICENSE="t"),
        ],
        "resolve": {
            "root": "shell",
            "nodes": [
                {"id": "shell", "deps": [dep("linked", None), dep("buildonly", "build")]},
                {"id": "linked", "deps": [dep("deep", None), dep("testonly", "dev")]},
                {"id": "deep", "deps": []},
                {"id": "buildonly", "deps": []},
                {"id": "testonly", "deps": []},
            ],
        },
    }
    got = [(c.name, c.licence, c.texts) for c in lic.rust_components(metadata)]
    assert got == [("deep", "Apache-2.0", ("deep",)), ("linked", "MIT", ("linked",))]


def test_render_prints_each_text_once_and_names_packages_without_one() -> None:
    lic = _module()
    c = lic.Component
    out = lic.render(
        [
            c("Python", "alpha", "1.0", "MIT", ("Copyright A\nMIT text",)),
            c("Rust", "beta", "2.0", "MIT", ("Copyright A\r\nMIT text\n",)),
            c("JavaScript", "gamma", "3.0", "ISC", ()),
        ],
        "0.1.0",
    )
    assert out.count("MIT text") == 1
    assert "alpha 1.0, beta 2.0" in out
    assert "gamma 3.0 (JavaScript): ISC" in out.split("declared licence only")[1]


def test_spdx_choice_takes_every_and_and_the_first_or_with_a_text() -> None:
    lic = _module()
    have = {"MIT", "Apache-2.0", "LLVM-exception", "Unicode-3.0"}.__contains__
    assert lic.spdx_choice("MIT", have) == ["MIT"]
    assert lic.spdx_choice("GPL-3.0-only", have) is None
    assert lic.spdx_choice("BSD-2-Clause OR Apache-2.0 OR MIT", have) == ["Apache-2.0"]
    assert lic.spdx_choice("MIT/Apache-2.0", have) == ["MIT"]
    assert lic.spdx_choice("(MIT OR Apache-2.0) AND Unicode-3.0", have) == ["MIT", "Unicode-3.0"]
    assert lic.spdx_choice("MIT AND GPL-3.0-only", have) is None
    assert lic.spdx_choice("Apache-2.0 WITH LLVM-exception OR MIT", have) == [
        "Apache-2.0",
        "LLVM-exception",
    ]


def test_a_crate_without_a_licence_file_gets_the_vendored_text() -> None:
    lic = _module()
    bare = lic.Component("Rust", "alloc-stdlib", "0.3.0", "BSD-3-Clause", ())
    (text,) = lic.with_fallback(bare).texts
    assert "Copyright (c) 2016 Dropbox, Inc." in text


def test_a_package_without_a_licence_file_gets_its_spdx_text_and_authors() -> None:
    lic = _module()
    bare = lic.Component("Rust", "objc2", "0.6.5", "Zlib OR Apache-2.0 OR MIT", ())
    head, text = lic.with_fallback(bare, ["Ada Example <ada@example.org>"]).texts
    assert "objc2 0.6.5 came without its licence file" in head and "Zlib appears once" in head
    assert "Authors, as the package declares them: Ada Example." in head
    assert "example.org" not in head
    assert text.startswith("zlib License")
    unknown = lic.Component("Rust", "odd", "1.0.0", "LicenseRef-Odd", ())
    assert lic.with_fallback(unknown).texts == ()


def test_sbom_components_list_what_a_wheel_compiled_in() -> None:
    lic = _module()
    bom = {
        "components": [
            {
                "name": "ahash",
                "version": "0.8.12",
                "author": "Ada Example <ada@example.org>",
                "purl": "pkg:cargo/ahash@0.8.12",
                "licenses": [{"expression": "MIT OR Apache-2.0"}],
            },
            {"name": "openssl", "version": "4.1.1", "purl": "pkg:generic/openssl@4.1.1"},
            {"name": "mystery", "version": "1", "purl": "pkg:generic/mystery@1"},
        ]
    }
    got = {c.name: c for c in lic.sbom_components("wheelpkg", bom)}
    assert set(got) == {"wheelpkg/ahash", "wheelpkg/mystery"}  # OpenSSL is a native component
    assert got["wheelpkg/ahash"].ecosystem == "Rust" and got["wheelpkg/ahash"].texts
    assert got["wheelpkg/mystery"].texts == ()


def test_installed_wheels_with_an_sbom_have_a_text_for_every_part() -> None:
    lic = _module()
    found = lic.python_sboms(["cryptography", "pydantic-core"])
    assert any(c.name.startswith("pydantic-core/") for c in found)
    assert [c.name for c in found if not c.texts] == []


def test_native_components_cover_the_c_libraries_each_installer_carries() -> None:
    lic = _module()
    linux = {c.name.split(" ")[0]: c for c in lic.native_components("linux")}
    for name in ("OpenSSL", "SQLite", "libffi", "Expat", "XZ", "bzip2", "zstd", "mpdecimal"):
        assert name in linux
    for name in ("libedit", "ncurses", "zlib", "libxml2", "libxslt", "libiconv", "PyInstaller"):
        assert name in linux
    assert "GTK" in linux and "LGPL" in linux["GTK"].licence
    windows = {c.name.split(" ")[0] for c in lic.native_components("win32")}
    assert {"libedit", "GTK", "libuuid"}.isdisjoint(windows) and "OpenSSL" in windows
    for platform in ("linux", "darwin", "win32"):
        assert all(c.texts for c in lic.native_components(platform)), platform


def test_main_fails_when_a_component_has_no_licence_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lic = _module()
    good = lic.Component("Rust", "fine", "1.0.0", "MIT", ("MIT text",))
    bare = lic.Component("Rust", "odd", "1.0.0", "LicenseRef-Odd", ())
    out = tmp_path / "THIRD_PARTY_LICENSES.txt"
    monkeypatch.setattr(lic, "collect", lambda platform: [good, bare])
    assert lic.main(["--out", str(out)]) == 1
    assert "odd 1.0.0" in capsys.readouterr().err and not out.exists()
    monkeypatch.setattr(lic, "collect", lambda platform: [good])
    assert lic.main(["--out", str(out)]) == 0 and "MIT text" in out.read_text("utf-8")
