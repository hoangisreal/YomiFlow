# `desktop/src-tauri/` — the Tauri shell

## Rules
- The shell starts the Python sidecar, hands it a token over stdin and waits for `READY <port>`.
- Commands (`sidecar_info`, `update_check`, `update_install`, `notify`) are mirrored in `lib/sidecar.ts` and
  `lib/desktop.ts`: change both sides.
- The capabilities file allows no file system or shell plugin.
- The Rust version in CI equals `rust-toolchain.toml`. From source: see `CONTRIBUTING.md`.

## Files
- `src/main.rs`: `Sidecar`, `SidecarInfo`, `sidecar_info`, `UpdateInfo`, `updater_enabled`
- `src/tests.rs`: startup, updater error and sidecar lifecycle tests without a window

Check: `cargo fmt --check`, `cargo clippy`, `cargo test` in this folder. ADRs: 0011, 0013.
