# `desktop/scripts/`, `desktop/sidecar/` — building and checking the desktop app

## Rules
- Non-Python package data ships through `--collect-data=yomiflow` in `desktop/sidecar/build.py`.
- A new bundled dependency needs a licence text (`desktop/licenses/`), or `third_party_licenses.py` fails.

## Files
- `openapi.py`: `schema` (API snapshot the frontend types come from)
- `e2e_server.py`: sidecar with the echo model for Playwright
- `readme_demo_server.py`: `demo_reply` (invented library for README screenshots)
- `smoke.py`: `run`, `wait_gone` (built app starts, talks to the sidecar, leaves no orphan)
- `release_manifest.py`: `checksums`, `manifest`, `verify_signature` (updater manifest)
- `third_party_licenses.py`: `spdx_texts`, `python_components` (writes the licences an installer bundles)
- `lgpl_sources.py`: `bundled_libraries`, `fetch` (sources of bundled LGPL libraries)
- `desktop/sidecar/build.py`: `main` (PyInstaller) · `desktop/sidecar/entry.py`: its entry point
