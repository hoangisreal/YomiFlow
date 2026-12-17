"""PyInstaller entry point for the frozen sidecar (see build.py)."""

import sys

from yomiflow.sidecar import main

if __name__ == "__main__":
    sys.exit(main())
