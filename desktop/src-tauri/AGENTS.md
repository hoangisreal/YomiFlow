# `desktop/src-tauri/` — the Tauri shell

## Rules
- The shell starts the Python sidecar, hands it a token over stdin and waits for `READY <port>`.
- Commands (`sidecar_info`, `update_check`, `update_install`, `notify`) are mirrored in `lib/desktop/sidecar.ts`
  and `lib/desktop/desktop.ts`: change both sides.
- The capabilities file allows no file system or shell plugin.
- The Rust version in CI equals `rust-toolchain.toml`. From source: see `CONTRIBUTING.md`.

## Files
- `src/main.rs`: `main` (plugins, commands, exit), `notify`, `smoke_done` (CI)
- `src/sidecar.rs`: `Sidecar`, `sidecar_info`, `start_sidecar`, `stop_sidecar`, `health_check`
- `src/updater.rs`: `update_check`, `update_install`, `UpdateInfo`, `updater_enabled`, `classify_update_error`
- `src/sidecar/tests.rs`, `src/updater/tests.rs`: tests without a window

Check: `cargo fmt --check`, `cargo clippy`, `cargo test` in this folder. ADRs: 0011, 0013.
