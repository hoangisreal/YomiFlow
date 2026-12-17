"""Source of the LGPL libraries the installers carry, attached to the draft release.

The Linux AppImage carries GTK, GLib, WebKitGTK and the libraries they load, copied unmodified
from the Ubuntu 22.04 packages of the runner that built it; lxml's wheels link libiconv in
statically. Whoever gets those binaries may ask for the matching source, so a release ships it:

    lgpl_sources.py manifest <file.AppImage> <list.tsv>  # on the runner that built it
    lgpl_sources.py debsrc <out> <list.tsv>...           # the source packages they name
    lgpl_sources.py libiconv <out>                       # the libiconv versions lxml uses

Standard library only. Exit 1 when a source cannot be fetched: a release without it would not
meet the licence.
"""

from __future__ import annotations

import hashlib
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LIBICONV_URL = "https://ftp.gnu.org/pub/gnu/libiconv/libiconv-{version}.tar.gz"
TIMEOUT_S = 120
_LGPL = re.compile(r"LGPL|Lesser General Public|Library General Public", re.IGNORECASE)


def fetch(url: str, attempts: int = 3) -> bytes:
    if not url.startswith("https://"):
        raise SystemExit(f"refusing a non-https download: {url}")
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT_S) as reply:
                return bytes(reply.read())
        except OSError:  # URLError, a timeout, a reset: mirrors have bad minutes
            if attempt == attempts - 1:
                raise
            time.sleep(10 * (attempt + 1))
    raise AssertionError("unreachable")


# ------------------------------------------------------------------------------- libiconv


def locked(lock_text: str, name: str) -> dict[str, Any]:
    """The uv.lock entry of a package."""
    for package in tomllib.loads(lock_text).get("package", []):
        if package.get("name") == name:
            return dict(package)
    raise SystemExit(f"{name} is not in uv.lock")


def iconv_versions(pyproject_text: str) -> list[str]:
    """Every LIBICONV_VERSION lxml's cibuildwheel setup builds its wheels with."""
    found: set[str] = set()

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "LIBICONV_VERSION" and isinstance(value, str):
                    found.add(value)
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(tomllib.loads(pyproject_text).get("tool", {}).get("cibuildwheel", {}))
    return sorted(found)


def known_hashes(buildlibxml_text: str) -> dict[str, str]:
    """The sha256 lxml's build script checks for each library tarball."""
    pairs = re.findall(r"^\s*([0-9a-f]{64})\s+(\S+)\s*$", buildlibxml_text, re.MULTILINE)
    return {name: digest for digest, name in pairs}


def _member(tar: tarfile.TarFile, suffix: str) -> str:
    for info in tar.getmembers():
        if info.isfile() and info.name.count("/") == 1 and info.name.endswith("/" + suffix):
            handle = tar.extractfile(info)
            if handle is not None:
                return handle.read().decode("utf-8")
    raise SystemExit(f"lxml sdist has no {suffix}")


def libiconv(lock_text: str, out: Path) -> list[str]:
    """Write each libiconv tarball lxml's wheels are built from into ``out``, checked against
    the hash lxml's own build checks. Returns the file names."""
    entry = locked(lock_text, "lxml")
    sdist = entry["sdist"]
    data = fetch(sdist["url"])
    if "sha256:" + hashlib.sha256(data).hexdigest() != sdist["hash"]:
        raise SystemExit("lxml sdist does not match the sha256 in uv.lock")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:  # read, never extracted
        versions = iconv_versions(_member(tar, "pyproject.toml"))
        hashes = known_hashes(_member(tar, "buildlibxml.py"))
    if not versions:
        raise SystemExit(f"lxml {entry['version']} names no LIBICONV_VERSION")
    out.mkdir(parents=True, exist_ok=True)
    names = []
    for version in versions:
        name = f"libiconv-{version}.tar.gz"
        blob = fetch(LIBICONV_URL.format(version=version))
        if hashes.get(name) != hashlib.sha256(blob).hexdigest():
            raise SystemExit(f"{name}: sha256 differs from the one lxml's build checks")
        (out / name).write_bytes(blob)
        names.append(name)
    (out / "README.txt").write_text(
        f"libiconv source used by the lxml {entry['version']} wheels the sidecar bundles "
        f"(statically linked): {', '.join(names)}. From {LIBICONV_URL.format(version='<v>')}, "
        "checked against the sha256 in lxml's buildlibxml.py.\n",
        encoding="utf-8",
    )
    return names


# ------------------------------------------------------------------------------- AppImage


def bundled_libraries(root: Path) -> list[str]:
    """File names of the shared libraries under the AppImage's usr/lib."""
    return sorted(
        {p.name for p in (root / "usr/lib").rglob("*") if p.is_file() and ".so" in p.name}
    )


def owners(dpkg_output: str) -> dict[str, str]:
    """``dpkg -S`` lines → {library file name: binary package}."""
    found: dict[str, str] = {}
    for line in dpkg_output.splitlines():
        package, sep, path = line.partition(": ")
        if not sep or package.startswith("dpkg") or "," in package or " " in package:
            continue
        found[Path(path.strip()).name] = package.split(":")[0]
    return found


def is_lgpl(copyright_text: str) -> bool:
    return bool(_LGPL.search(copyright_text))


def _run(argv: list[str], cwd: Path | None = None) -> str:
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    return done.stdout


def manifest(image: Path) -> list[tuple[str, str, str]]:
    """(library, binary package, "source=version") for every library in the AppImage that comes
    from a package with an LGPL part; "" for the package/source of one that does not."""
    with tempfile.TemporaryDirectory() as work:
        subprocess.run(
            [str(image.resolve()), "--appimage-extract"], cwd=work, check=True, capture_output=True
        )
        libs = bundled_libraries(Path(work) / "squashfs-root")
    owned = owners(_run(["dpkg", "-S", *(f"*/{name}" for name in libs)]))
    rows = []
    for name in libs:
        package = owned.get(name, "")
        copyright_file = Path("/usr/share/doc") / package / "copyright"
        text = (
            copyright_file.read_text("utf-8", "replace")
            if package and copyright_file.exists()
            else ""
        )
        if not is_lgpl(text):
            rows.append((name, package, ""))
            continue
        src = _run(["dpkg-query", "-W", "-f=${source:Package}=${source:Version}", package]).strip()
        rows.append((name, package, src))
    return rows


def debsrc(rows: list[tuple[str, str, str]], out: Path) -> list[str]:
    """Download each "source=version" of ``rows``: from the Ubuntu archive (deb-src), else from
    Launchpad, which keeps every version a security update has since replaced."""
    out.mkdir(parents=True, exist_ok=True)
    wanted = sorted({src for _, _, src in rows if src})
    failed = []
    for src in wanted:
        name, _, version = src.partition("=")
        tries = (
            ["apt-get", "source", "--download-only", src],
            ["pull-lp-source", "--download-only", name, version],
        )
        if not any(
            subprocess.run(argv, cwd=out, capture_output=True, check=False).returncode == 0
            for argv in tries
        ):
            failed.append(src)
    lines = [
        f"{lib}: {pkg} -> {src}" if src else f"{lib}: {pkg or 'not from a package'} (no LGPL part)"
        for lib, pkg, src in rows
    ]
    (out / "MANIFEST.txt").write_text(
        "Libraries in the YomiFlow AppImage and the Ubuntu source packages they come from.\n\n"
        + "\n".join(lines)
        + "\n",
        encoding="utf-8",
    )
    if failed:
        raise SystemExit(f"no source found for: {', '.join(failed)}")
    return wanted


def read_rows(text: str) -> list[tuple[str, str, str]]:
    rows = []
    for line in text.splitlines():
        if line.strip():
            lib, pkg, src = [*line.split("\t"), "", ""][:3]
            rows.append((lib, pkg, src))
    return rows


def main(argv: list[str]) -> int:
    if len(argv) == 3 and argv[0] == "manifest":
        rows = manifest(Path(argv[1]))
        Path(argv[2]).write_text("".join(f"{a}\t{b}\t{c}\n" for a, b, c in rows), "utf-8")
        print(f"{len(rows)} libraries, {sum(1 for r in rows if r[2])} from LGPL packages")
        return 0
    if len(argv) >= 3 and argv[0] == "debsrc":  # debsrc <out> <list.tsv>... (one per arch)
        rows = [
            (f"[{Path(listed).stem.rsplit('-', 1)[-1]}] {lib}", pkg, src)
            for listed in argv[2:]
            for lib, pkg, src in read_rows(Path(listed).read_text(encoding="utf-8"))
        ]
        print("\n".join(debsrc(rows, Path(argv[1]))))
        return 0
    if len(argv) == 2 and argv[0] == "libiconv":
        lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
        print("\n".join(libiconv(lock, Path(argv[1]))))
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
