# `desktop/` — the Tauri shell, the frozen sidecar and their build scripts

The React UI has its own guide, `desktop/app/`.

## Rules
- The shell starts the Python sidecar, hands it a token over stdin and waits for `READY <port>`.
- Commands (`sidecar_info`, `update_check`, `update_install`, `notify`, `set_unsaved`, `close_window`, `dropped_files`,
  `dropped_file`) are mirrored in `lib/desktop/sidecar.ts`, `lib/desktop/desktop.ts` and
  `lib/desktop/drops.ts`: change both sides.
- The capabilities file allows no file system or shell plugin. The page never sends a path: files dropped on Linux are
  read by their number in the list the shell made.
- The Rust version in CI equals `src-tauri/rust-toolchain.toml`. Running from source: `CONTRIBUTING.md`.
- Python package data ships through `--collect-data=yomiflow` in `sidecar/build.py`.
- A new bundled dependency needs a licence text (`licenses/`), or `scripts/third_party_licenses.py` fails.

## Files
Shell
- `src-tauri/src/main.rs`: `main` (plugins, commands, exit), `notify`, `smoke_done` (CI)
- `src-tauri/src/sidecar.rs`: `Sidecar`, `sidecar_info`, `start_sidecar`, `stop_sidecar`, `health_check`
- `src-tauri/src/updater.rs`: `update_check`, `update_install`, `UpdateInfo`, `updater_enabled`,
  `classify_update_error`
- `src-tauri/src/closing.rs`: `Unsaved`, `set_unsaved`, `close_window` (asks the page before the window closes),
  `quit_closes_window` (macOS: Cmd+Q asks too)
- `src-tauri/src/dropped.rs`: `Dropped`, `dropped_files`, `dropped_file` (Linux, where WebKitGTK hides dropped files)
- `src-tauri/src/sidecar/tests.rs`, `src-tauri/src/updater/tests.rs`, `src-tauri/src/dropped/tests.rs`: no window

Sidecar and scripts
- `sidecar/build.py`: `main` (PyInstaller), `build_native` (PyO3) · `sidecar/entry.py`: its entry point
- `scripts/openapi.py`: `schema` (API snapshot the frontend types come from)
- `scripts/e2e_server.py`: sidecar with the echo model for Playwright
- `scripts/perf_library_server.py`: `add_books`, `add_long_novel` (200 invented books with full-size covers and a novel
  with 2,000-line chapters; `--build DIR` only writes them)
- `scripts/perf_app.mjs`: `SCENARIOS`, `measure` (frame times of the real Linux app on a hidden display; by hand, not in
  CI; its options are at the top) · `scripts/perf_marks.mjs`: `pageMarks`, `breakdown` (reads its sysprof capture)
- `scripts/readme_demo_server.py`: `demo_reply` (invented library for README screenshots)
- `scripts/smoke.py`: `run`, `wait_gone`, `check_cmd_q` (built app starts, talks to the sidecar, leaves no orphan)
- `scripts/release_manifest.py`: `checksums`, `manifest`, `verify_signature` (updater manifest)
- `scripts/third_party_licenses.py`: `spdx_texts`, `python_components` (licences an installer bundles)
- `scripts/lgpl_sources.py`: `bundled_libraries`, `fetch` (sources of bundled LGPL libraries)

Check: `cargo fmt --check`, `cargo clippy`, `cargo test` in `src-tauri/`; `tests/tooling/`. ADRs: 0011, 0013.
