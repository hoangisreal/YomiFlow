"""Freeze the sidecar into desktop/sidecar-dist/yomiflow-sidecar/ (PyInstaller onedir).

Onedir, not onefile: onefile unpacks to a temp dir on every launch and runs as a bootloader
parent plus a child, so the PID the shell holds is not the server (ADR-0013).

Run: uv run --group build python desktop/sidecar/build.py
"""

import sys
from pathlib import Path

import PyInstaller.__main__

HERE = Path(__file__).resolve().parent


def main() -> None:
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
