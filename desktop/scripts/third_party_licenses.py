"""Write THIRD_PARTY_LICENSES.txt: the licence of everything an installer bundles.

Covers the sidecar's runtime Python packages (uv's lock, those installed for this OS), the CPython
runtime it freezes, the JavaScript in the app bundle (``pnpm licenses --prod``) and the Rust
crates linked into the shell (``cargo metadata``, normal dependencies for this host), plus what
those carry compiled in: the C libraries of CPython and lxml, the crates listed in a wheel's SBOM,
the PyInstaller bootloader and, in the Linux AppImage, GTK and WebKitGTK. A package that ships no
licence file gets its text from desktop/licenses (the package's own file, else the SPDX text of its
declared licence); the script fails when a component still has none. The fonts have their own
OFL files (THIRD_PARTY_NOTICES.md). Run on the machine that builds the installer, after
``uv sync`` and ``pnpm --dir desktop/app install`` (the desktop workflow does):

    uv run python desktop/scripts/third_party_licenses.py
"""

from __future__ import annotations

import argparse
import importlib.metadata as md
import json
import re
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "desktop/sidecar-dist/THIRD_PARTY_LICENSES.txt"
LICENCES = ROOT / "desktop/licenses"  # texts for what ships none: spdx/, crates/, native/
LICENCE_NAME = re.compile(r"(?i)^(licen[cs]e|copying|notice|unlicense)([-._ ].*)?$")
CODE_SUFFIXES = {".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".rs", ".json", ".html"}
_EXPORT_NAME = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==")
_SPDX_TOKEN = re.compile(r"[()]|[^\s()]+")
_EMAIL = re.compile(r"\s*<[^>]*>")


@dataclass(frozen=True)
class Component:
    ecosystem: str  # Python | JavaScript | Rust | Native
    name: str
    version: str
    licence: str  # as the package declares it (SPDX when it uses one); "" when it does not
    texts: tuple[str, ...]  # its licence / notice files, verbatim


def _is_licence(name: str) -> bool:
    return bool(LICENCE_NAME.match(name)) and Path(name).suffix.lower() not in CODE_SUFFIXES


def licence_files(folder: Path) -> tuple[str, ...]:
    """The licence and notice files at the top of a package folder, by file name."""
    if not folder.is_dir():
        return ()
    files = sorted(p for p in folder.iterdir() if p.is_file() and _is_licence(p.name))
    return tuple(p.read_text(encoding="utf-8", errors="replace") for p in files)


# --------------------------------------------------------------------------- fallback texts
def spdx_choice(expr: str, have: Callable[[str], bool]) -> list[str] | None:
    """The licence ids to ship for an SPDX expression: every side of an AND and of a WITH, the
    first OR alternative whose texts all exist (``/`` is the old Cargo spelling of OR); None
    when no choice has every text."""
    tokens = _SPDX_TOKEN.findall(expr.replace("/", " OR "))
    pos = 0

    def peek(word: str) -> bool:
        return pos < len(tokens) and tokens[pos].upper() == word

    def any_of() -> list[str] | None:
        nonlocal pos
        options = [all_of()]
        while peek("OR"):
            pos += 1
            options.append(all_of())
        return next((o for o in options if o is not None), None)

    def all_of() -> list[str] | None:
        nonlocal pos
        ids = one()
        while peek("AND"):
            pos += 1
            more = one()
            ids = None if ids is None or more is None else ids + more
        return ids

    def one() -> list[str] | None:
        nonlocal pos
        if pos >= len(tokens):
            return None
        token = tokens[pos]
        pos += 1
        if token == "(":
            ids = any_of()
            pos += 1  # ")"
        else:
            name = token.removesuffix("+")
            ids = [name] if have(name) else None
        while peek("WITH") and pos + 1 < len(tokens):
            exception = tokens[pos + 1]
            pos += 2
            ids = None if ids is None or not have(exception) else [*ids, exception]
        return ids

    chosen = any_of()
    return chosen if pos == len(tokens) else None


def spdx_ids(expr: str, folder: Path = LICENCES / "spdx") -> list[str]:
    """The licence ids of a declared licence the project has texts for; [] when one is missing."""
    ids = spdx_choice(expr, lambda i: (folder / f"{i}.txt").is_file()) if expr.strip() else None
    return ids or []


def spdx_texts(expr: str, folder: Path = LICENCES / "spdx") -> tuple[str, ...]:
    """The SPDX texts of a declared licence, from the project's copies; () when one is missing."""
    return tuple((folder / f"{i}.txt").read_text(encoding="utf-8") for i in spdx_ids(expr, folder))


def with_fallback(c: Component, authors: Iterable[str] = ()) -> Component:
    """A component that ships no licence file gets the project's copy of one: the crate's own
    upstream text kept in desktop/licenses/crates, else the SPDX text of its declared licence,
    introduced by a note naming the licence and the authors the package declares (e-mail
    addresses dropped). The note is unique to the package; the SPDX text is printed once."""
    if c.texts:
        return c
    own = LICENCES / "crates" / f"{c.name}.txt"
    if c.ecosystem == "Rust" and own.is_file():
        return replace(c, texts=(own.read_text(encoding="utf-8"),))
    ids = spdx_ids(c.licence)
    if not ids:
        return c
    who = ", ".join(a for a in (_EMAIL.sub("", a).strip() for a in authors) if a)
    head = (
        f"{_label(c)} came without its licence file. Declared licence: {c.licence}; the text of "
        f"{' and '.join(ids)} appears once in this file, under the packages it covers."
    )
    if who:
        head += f"\nAuthors, as the package declares them: {who}."
    return replace(c, texts=(head, *spdx_texts(c.licence)))


# ------------------------------------------------------------------------------------ Python
def names_from_export(text: str) -> list[str]:
    """Package names in ``uv export --format requirements-txt`` output."""
    return [m.group(1) for line in text.splitlines() if (m := _EXPORT_NAME.match(line))]


def runtime_python_names() -> list[str]:
    out = subprocess.run(
        [
            "uv",
            "export",
            "--project",
            str(ROOT),
            "--frozen",
            "--no-dev",
            "--no-hashes",
            "--no-annotate",
            "--no-emit-project",
            "--format",
            "requirements-txt",
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    return names_from_export(out)


def _python_licence(meta: md.PackageMetadata) -> str:
    if expr := meta.get("License-Expression"):
        return str(expr)
    declared = str(meta.get("License") or "").strip()
    if declared and "\n" not in declared and len(declared) <= 80:
        return declared
    classifiers = [c.rsplit(" :: ", 1)[-1] for c in meta.get_all("Classifier") or ()]
    licences = [
        c
        for c, full in zip(classifiers, meta.get_all("Classifier") or (), strict=True)
        if full.startswith("License ::")
    ]
    return " / ".join(licences)


def python_components(names: Iterable[str]) -> list[Component]:
    """One component per installed distribution; names not installed here (another OS) skipped."""
    found: list[Component] = []
    for name in names:
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        texts = tuple(
            f.read_text(encoding="utf-8")
            for f in sorted(dist.files or (), key=str)
            if f.parts[0].endswith(".dist-info")
            and (_is_licence(f.name) or "licenses" in f.parts[1:-1])
        )
        meta = dist.metadata
        found.append(Component("Python", meta["Name"], dist.version, _python_licence(meta), texts))
    return found


def cpython_component() -> Component:
    stdlib = Path(sysconfig.get_paths()["stdlib"])
    for path in (stdlib / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            break
    else:
        text = (
            "Python Software Foundation License; full text: https://docs.python.org/3/license.html"
        )
    version = ".".join(map(str, sys.version_info[:3]))
    return Component("Python", "CPython", version, "PSF-2.0", (text,))


def sbom_components(owner: str, bom: dict[str, Any]) -> list[Component]:
    """What a wheel compiled in, from its CycloneDX SBOM (``.dist-info/sboms``, PEP 770): the
    Rust crates of cryptography and pydantic-core. A part without a declared licence that is one of
    the native libraries below (OpenSSL in cryptography) is covered there."""
    native = {n.name.split(" ")[0].lower() for n in NATIVE}
    found = []
    for part in bom.get("components", ()):
        declared = [
            str(entry.get("expression") or entry.get("license", {}).get("id") or "")
            for entry in part.get("licenses", ())
        ]
        declared = [d for d in declared if d]
        if not declared and part["name"].lower() in native:
            continue
        licence = " AND ".join(f"({d})" if len(declared) > 1 else d for d in declared)
        kind = "Rust" if str(part.get("purl", "")).startswith("pkg:cargo/") else "Native"
        authors = [part["author"]] if part.get("author") else []
        c = Component(kind, f"{owner}/{part['name']}", str(part.get("version", "")), licence, ())
        found.append(with_fallback(c, authors))
    return found


def python_sboms(names: Iterable[str]) -> list[Component]:
    """The SBOM parts of each installed runtime distribution (names not installed skipped)."""
    found: list[Component] = []
    for name in names:
        try:
            dist = md.distribution(name)
        except md.PackageNotFoundError:
            continue
        for f in sorted(dist.files or (), key=str):
            if (
                f.parts[0].endswith(".dist-info")
                and "sboms" in f.parts[1:-1]
                and f.suffix == ".json"
            ):
                bom = json.loads(f.read_text(encoding="utf-8"))
                found += sbom_components(name, bom)
    return found


# ------------------------------------------------------------------------------------ Native
@dataclass(frozen=True)
class Native:
    name: str  # first word: the library
    licence: str
    files: tuple[str, ...]  # under desktop/licenses
    platforms: frozenset[str] = frozenset({"linux", "darwin", "win32"})


_UNIX = frozenset({"linux", "darwin"})
# Linked into the frozen sidecar: CPython from python-build-standalone (uv's Python, extension
# modules built into libpython), lxml's wheels (libxml2, libxslt, libiconv, zlib), cryptography's
# OpenSSL and PyInstaller's bootloader; and the system libraries the AppImage copies in.
NATIVE = (
    Native(
        "OpenSSL (CPython ssl and hashlib; cryptography)", "Apache-2.0", ("native/openssl.txt",)
    ),
    Native("SQLite (CPython sqlite3)", "blessing", ("native/sqlite.txt",)),
    Native("libffi (CPython ctypes)", "MIT", ("native/libffi.txt",)),
    Native("Expat (CPython pyexpat)", "MIT", ("native/expat.txt",)),
    Native("XZ Utils liblzma (CPython lzma)", "0BSD", ("native/xz.txt", "spdx/0BSD.txt")),
    Native("bzip2 (CPython bz2)", "bzip2-1.0.6", ("native/bzip2.txt",)),
    Native("zstd (CPython compression.zstd)", "BSD-3-Clause", ("native/zstd.txt",)),
    Native("zlib (CPython zlib; lxml)", "Zlib", ("native/zlib.txt",)),
    Native("mpdecimal (CPython decimal)", "BSD-2-Clause", ("native/mpdecimal.txt",)),
    Native("libedit (CPython readline)", "BSD-3-Clause", ("native/libedit.txt",), _UNIX),
    Native("ncurses (CPython curses, readline)", "X11", ("native/ncurses.txt",), _UNIX),
    Native(
        "libuuid from util-linux (CPython uuid)",
        "BSD-3-Clause",
        ("native/libuuid.txt",),
        frozenset({"linux"}),
    ),
    Native("libxml2 (lxml)", "MIT", ("native/libxml2.txt",)),
    Native("libxslt (lxml)", "MIT", ("native/libxslt.txt",)),
    Native("libiconv (lxml)", "LGPL-2.1-or-later", ("spdx/LGPL-2.1-or-later.txt",)),
    Native(
        "PyInstaller bootloader (the sidecar executable)",
        "GPL-2.0-or-later WITH Bootloader-exception",
        ("native/pyinstaller.txt",),
    ),
    Native(
        "GTK 3, GLib, WebKitGTK and their libraries (Linux AppImage only)",
        "LGPL-2.1-or-later AND BSD-2-Clause",
        ("native/appimage-gtk.txt", "spdx/LGPL-2.1-or-later.txt", "spdx/BSD-2-Clause.txt"),
        frozenset({"linux"}),
    ),
)


def native_components(platform: str, folder: Path = LICENCES) -> list[Component]:
    """The native libraries an installer for ``platform`` (sys.platform) carries."""
    found = []
    for n in NATIVE:
        if platform not in n.platforms:
            continue
        paths = [folder / f for f in n.files]
        texts = (
            tuple(p.read_text(encoding="utf-8") for p in paths)
            if all(p.is_file() for p in paths)
            else ()
        )
        found.append(Component("Native", n.name, "", n.licence, texts))
    return found


# -------------------------------------------------------------------------------- JavaScript
def js_components(listing: dict[str, Any]) -> list[Component]:
    """Components from ``pnpm licenses list --prod --json`` (licence → packages)."""
    found = []
    for packages in listing.values():
        for pkg in packages:
            for version, path in zip(pkg["versions"], pkg["paths"], strict=True):
                found.append(
                    Component(
                        "JavaScript",
                        pkg["name"],
                        version,
                        pkg.get("license") or "",
                        licence_files(Path(path)),
                    )
                )
    return sorted(found, key=lambda c: (c.name, c.version))


def pnpm_listing(app_dir: Path) -> dict[str, Any]:
    # On Windows pnpm is a .cmd shim; CreateProcess needs the resolved path from PATH.
    pnpm = shutil.which("pnpm") or "pnpm"
    out = subprocess.run(
        [pnpm, "--dir", str(app_dir), "licenses", "list", "--prod", "--json"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    ).stdout
    listing: dict[str, Any] = json.loads(out)
    return listing


# ------------------------------------------------------------------------------------- Rust
def rust_components(metadata: dict[str, Any]) -> list[Component]:
    """Crates reachable from the shell through normal (linked) dependencies; build scripts and
    dev dependencies do not end up in the binary."""
    nodes = {n["id"]: n for n in metadata["resolve"]["nodes"]}
    packages = {p["id"]: p for p in metadata["packages"]}
    root = metadata["resolve"]["root"]
    seen, todo = {root}, [root]
    while todo:
        for dep in nodes[todo.pop()]["deps"]:
            linked = any(k["kind"] is None for k in dep["dep_kinds"])
            if linked and dep["pkg"] not in seen:
                seen.add(dep["pkg"])
                todo.append(dep["pkg"])
    found = []
    for pid in seen - {root}:
        pkg = packages[pid]
        folder = Path(pkg["manifest_path"]).parent
        texts = licence_files(folder)
        if pkg.get("license_file") and not texts:
            texts = licence_files(folder / Path(pkg["license_file"]).parent)
        c = Component("Rust", pkg["name"], pkg["version"], pkg["license"] or "", texts)
        found.append(with_fallback(c, pkg.get("authors") or ()))
    return sorted(found, key=lambda c: (c.name, c.version))


def cargo_metadata(manifest: Path) -> dict[str, Any]:
    host = re.search(
        r"^host: (\S+)$",
        subprocess.run(
            ["rustc", "-vV"], check=True, capture_output=True, text=True, encoding="utf-8"
        ).stdout,
        re.M,
    )
    cmd = ["cargo", "metadata", "--format-version", "1", "--locked", "--manifest-path"]
    cmd.append(str(manifest))
    if host:
        cmd += ["--filter-platform", host.group(1)]
    out = subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8").stdout
    metadata: dict[str, Any] = json.loads(out)
    return metadata


# ----------------------------------------------------------------------------------- output
def _label(c: Component) -> str:
    return f"{c.name} {c.version}".strip()


def render(components: list[Component], version: str) -> str:
    """The list of components, then each distinct licence text once with who it covers."""
    lines = [
        f"Third-party licences — YomiFlow {version}",
        "",
        "YomiFlow is AGPL-3.0-or-later (LICENSE). It bundles the software below; each licence text",
        "is printed once, after the packages it covers. Fonts: THIRD_PARTY_NOTICES.md and the",
        "OFL files next to this one. Generated by desktop/scripts/third_party_licenses.py.",
        "",
        "== Components ==",
    ]
    lines += [f"{c.ecosystem:<10} {_label(c):<48} {c.licence}" for c in components]
    # Texts that differ only in wrapping or indentation (common with Apache-2.0) count as one.
    by_text: dict[str, tuple[str, list[Component]]] = {}
    for c in components:
        for text in c.texts:
            key = " ".join(text.split())
            owners = by_text.setdefault(key, (text.replace("\r\n", "\n").strip(), []))[1]
            if c not in owners:
                owners.append(c)
    lines += ["", "== Licence texts =="]
    for text, owners in by_text.values():
        lines += ["", "-" * 78, ", ".join(_label(c) for c in owners), "-" * 78, text]
    bare = [c for c in components if not c.texts]
    if bare:
        lines += ["", "== Packages that ship no licence file (declared licence only) =="]
        lines += [f"{_label(c)} ({c.ecosystem}): {c.licence or 'not declared'}" for c in bare]
    return "\n".join(lines) + "\n"


def collect(platform: str) -> list[Component]:
    """Everything an installer built on this machine for ``platform`` carries."""
    names = runtime_python_names()
    components = [
        cpython_component(),
        *native_components(platform),
        *sorted(python_components(names), key=lambda c: c.name.lower()),
        *python_sboms(names),
        *js_components(pnpm_listing(ROOT / "desktop/app")),
        *rust_components(cargo_metadata(ROOT / "desktop/src-tauri/Cargo.toml")),
        *rust_components(cargo_metadata(ROOT / "bench/context/Cargo.toml")),
    ]
    return list({(c.ecosystem, c.name, c.version): with_fallback(c) for c in components}.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    components = collect(sys.platform)
    missing = [c for c in components if not c.texts]
    if missing:
        for c in missing:
            print(
                f"no licence text: {c.ecosystem} {_label(c)} ({c.licence or 'none declared'})",
                file=sys.stderr,
            )
        print(
            "add desktop/licenses/crates/<crate>.txt, or spdx/<ID>.txt for its licence",
            file=sys.stderr,
        )
        return 1
    version = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text("utf-8"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render(components, version["version"]), encoding="utf-8")
    print(f"{args.out}: {len(components)} components, each with its licence text")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
