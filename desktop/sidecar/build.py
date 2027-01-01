"""Freeze the sidecar into desktop/sidecar-dist/yomiflow-sidecar/ (PyInstaller onedir).

Onedir, not onefile: onefile unpacks to a temp dir on every launch and runs as a bootloader
parent plus a child, so the PID the shell holds is not the server (ADR-0013).

Run: uv run --group build python desktop/sidecar/build.py
"""

import os
import shutil
import subprocess
import sys
import sysconfig
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build_native() -> Path:
    """Build with the interpreter that will be frozen, not the runner's system Python."""
    crate = HERE.parents[1] / "bench/context"
    target = crate / "target"
    # On macOS the importing interpreter supplies CPython symbols at load time.
    # Pass this only to the extension, never to dependency build scripts.
    args = (
        ["--", "-C", "link-arg=-Wl,-undefined,dynamic_lookup"] if sys.platform == "darwin" else []
    )
    subprocess.run(
        [
            "cargo",
            "rustc",
            "--lib",
            "--locked",
            "--release",
            "--manifest-path",
            str(crate / "Cargo.toml"),
            "--target-dir",
            str(target),
            *args,
        ],
        check=True,
        env={**os.environ, "PYO3_PYTHON": sys.executable, "PYO3_BUILD_EXTENSION_MODULE": "1"},
    )
    filename = {"win32": "yf_context.dll", "darwin": "libyf_context.dylib"}.get(
        sys.platform, "libyf_context.so"
    )
    stage = target / "python"
    stage.mkdir(exist_ok=True)
    module = stage / f"yf_context{sysconfig.get_config_var('EXT_SUFFIX')}"
    shutil.copy2(target / "release" / filename, module)
    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import sys; sys.path.insert(0,sys.argv[1]); import yf_context as yf; "
            "assert yf.batches([(1.,False)],2.)==[]",
            str(stage),
        ],
        check=True,
    )
    return module


def main() -> None:
    module = build_native()
    if sys.argv[1:] == ["--native-only"]:
        return
    import PyInstaller.__main__

    PyInstaller.__main__.run(
        [
            str(HERE / "entry.py"),
            "--name=yomiflow-sidecar",
            "--onedir",
            "--noconfirm",
            "--clean",
            # Console app: the shell talks to it over stdin/stdout and hides the window itself.
            "--console",
            # Non-Python files (SQL migrations, xungho.toml) are not found by import
            # analysis; without them the sidecar dies opening the database.
            "--collect-data=yomiflow",
            f"--add-binary={module}:.",
            # Providers are imported lazily inside make_provider(): pull them in explicitly.
            "--collect-submodules=yomiflow",
            f"--distpath={HERE.parent / 'sidecar-dist'}",
            f"--workpath={HERE.parent / 'sidecar-build'}",
            f"--specpath={HERE.parent / 'sidecar-build'}",
            *sys.argv[1:],
        ]
    )


if __name__ == "__main__":
    main()
