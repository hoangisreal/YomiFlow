"""The draft release carries the source of the LGPL libraries the installers ship."""

import hashlib
import importlib.util
import io
import re
import tarfile
from pathlib import Path
from types import ModuleType

import pytest
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
WORKFLOW = (ROOT / ".github/workflows/desktop.yml").read_text(encoding="utf-8")


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "lgpl_sources", ROOT / "desktop/scripts/lgpl_sources.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LXML_PYPROJECT = """
[tool.cibuildwheel]
environment = {STATIC_DEPS="true", LIBICONV_VERSION = "1.18", LIBXML2_VERSION = "2.14.6"}

[[tool.cibuildwheel.overrides]]
select = "*linux_x86_64"
environment.CFLAGS = "-O3"

[tool.cibuildwheel.windows]
environment = {STATIC_DEPS="true", LIBICONV_VERSION = "1.19"}
"""


def test_the_libiconv_versions_come_from_lxmls_wheel_build() -> None:
    m = _module()
    assert m.iconv_versions(LXML_PYPROJECT) == ["1.18", "1.19"]
    lock = '[[package]]\nname = "lxml"\nversion = "6.2.1"\n\n[[package]]\nname = "x"\n'
    assert m.locked(lock, "lxml")["version"] == "6.2.1"
    hashes = m.known_hashes("    " + "ab" * 32 + "  libiconv-1.18.tar.gz\n    short line\n")
    assert hashes == {"libiconv-1.18.tar.gz": "ab" * 32}


def _sdist(files: dict[str, str]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


def test_libiconv_is_fetched_only_when_its_hash_matches_lxmls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    m = _module()
    good = b"libiconv source"
    digest = hashlib.sha256(good).hexdigest()
    files = {
        "lxml-6.2.1/pyproject.toml": '[tool.cibuildwheel]\nenvironment = {LIBICONV_VERSION="1.18"}',
        "lxml-6.2.1/buildlibxml.py": f"    {digest}  libiconv-1.18.tar.gz\n",
    }
    sdist = _sdist(files)
    lock = (
        '[[package]]\nname = "lxml"\nversion = "6.2.1"\n'
        f'sdist = {{ url = "https://files.example/lxml-6.2.1.tar.gz", '
        f'hash = "sha256:{hashlib.sha256(sdist).hexdigest()}" }}\n'
    )
    served = {"https://files.example/lxml-6.2.1.tar.gz": sdist}
    monkeypatch.setattr(m, "fetch", lambda url: served[url])
    served[m.LIBICONV_URL.format(version="1.18")] = good
    assert m.libiconv(lock, tmp_path / "out") == ["libiconv-1.18.tar.gz"]
    assert (tmp_path / "out/libiconv-1.18.tar.gz").read_bytes() == good
    served[m.LIBICONV_URL.format(version="1.18")] = b"tampered"
    with pytest.raises(SystemExit, match="sha256"):
        m.libiconv(lock, tmp_path / "again")


def test_appimage_libraries_map_to_lgpl_source_packages(tmp_path: Path) -> None:
    m = _module()
    lib = tmp_path / "squashfs-root/usr/lib/x86_64-linux-gnu"
    lib.mkdir(parents=True)
    for name in ("libgtk-3.so.0", "libpng16.so.16", "README"):
        (lib / name).write_text("x")
    assert m.bundled_libraries(tmp_path / "squashfs-root") == ["libgtk-3.so.0", "libpng16.so.16"]
    out = (
        "libgtk-3-0:amd64: /usr/lib/x86_64-linux-gnu/libgtk-3.so.0\n"
        "libpng16-16:amd64: /usr/lib/x86_64-linux-gnu/libpng16.so.16\n"
        "dpkg-query: no path found matching pattern */libmine.so\n"
    )
    assert m.owners(out) == {"libgtk-3.so.0": "libgtk-3-0", "libpng16.so.16": "libpng16-16"}
    assert m.is_lgpl("License: LGPL-2.1+\n") and m.is_lgpl("GNU Library General Public License")
    assert not m.is_lgpl("License: libpng-2.0\n")


def test_a_version_gone_from_the_archive_comes_from_launchpad(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A security update between image refreshes drops the installed version
    # from jammy-updates, and apt-get source fails for it.
    m = _module()
    tried: list[list[str]] = []

    class Done:
        def __init__(self, code: int) -> None:
            self.returncode = code

    def run(argv: list[str], **_k: object) -> Done:
        tried.append(argv)
        return Done(1 if argv[0] == "apt-get" else 0)

    monkeypatch.setattr(m.subprocess, "run", run)
    rows = m.read_rows(
        "libgtk-3.so.0\tlibgtk-3-0\tgtk+3.0=3.24.33-1ubuntu2.2\nlibpng16.so.16\tlibpng16-16\t\n"
    )
    assert m.debsrc(rows, tmp_path) == ["gtk+3.0=3.24.33-1ubuntu2.2"]
    assert tried[1] == ["pull-lp-source", "--download-only", "gtk+3.0", "3.24.33-1ubuntu2.2"]
    listed = (tmp_path / "MANIFEST.txt").read_text(encoding="utf-8")
    assert "libgtk-3-0 -> gtk+3.0=3.24.33-1ubuntu2.2" in listed and "(no LGPL part)" in listed
    monkeypatch.setattr(m.subprocess, "run", lambda argv, **_k: Done(1))
    with pytest.raises(SystemExit, match="gtk"):
        m.debsrc(rows, tmp_path)
    # One list per architecture: the same source is fetched once, each library keeps its arch.
    monkeypatch.setattr(m.subprocess, "run", run)
    for arch in ("X64", "ARM64"):
        (tmp_path / f"lgpl-manifest-{arch}.tsv").write_text(
            "libgtk-3.so.0\tlibgtk-3-0\tgtk+3.0=3.24.33-1ubuntu2.2\n", encoding="utf-8"
        )
    tried.clear()
    lists = [str(tmp_path / f"lgpl-manifest-{a}.tsv") for a in ("X64", "ARM64")]
    assert m.main(["debsrc", str(tmp_path / "both"), *lists]) == 0
    assert len([t for t in tried if t[0] == "pull-lp-source"]) == 1
    both = (tmp_path / "both/MANIFEST.txt").read_text(encoding="utf-8")
    assert "[X64] libgtk-3.so.0" in both and "[ARM64] libgtk-3.so.0" in both


def test_the_release_attaches_the_sources_without_blocking_a_rebuild() -> None:
    build = WORKFLOW.split("  lgpl-sources:", 1)[0]
    assert "lgpl_sources.py manifest" in build and "name: lgpl-manifest-${{ runner.arch }}" in build
    job = WORKFLOW.split("  lgpl-sources:", 1)[1].split("\n  release:", 1)[0]
    assert "needs: build" in job and "deb-src" in job and "ubuntu-dev-tools" in job
    assert "pattern: lgpl-manifest-*" in job  # x64 and arm64 lists, merged
    assert "lgpl_sources.py debsrc" in job and "lgpl_sources.py libiconv" in job
    name = re.search(r'dist/(YomiFlow_v\$\{ver\}_Linux_x64_LGPL-sources\.tar)"', job)
    assert name is not None and "name: yomiflow-lgpl-sources" in job
    release = WORKFLOW.split("\n  release:", 1)[1]
    assert "needs: [build, lgpl-sources, tests]" in release and "pattern: yomiflow-*" in release
    # The release job sums and uploads every file in dist; the name keeps its shape.
    pattern = re.compile(r"^YomiFlow_v[^_]+_(Windows|macOS|Linux)_(x64|arm64)(.*)$")
    assert pattern.match(name.group(1).replace("${ver}", "0.1.0"))
