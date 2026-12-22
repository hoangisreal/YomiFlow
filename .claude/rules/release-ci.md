---
paths:
  - .github/**
  - scripts/**
  - desktop/scripts/**
  - desktop/sidecar/**
  - bench/**
  - pyproject.toml
  - CHANGELOG.md
---

# Version, CI, release, public tree, benchmarks

- The version lives in eight files (Python, npm, Cargo, lockfiles). Change it only with
  `uv run python scripts/set_version.py X.Y.Z`, then regenerate the OpenAPI snapshot (`web-api.md`), which
  embeds it. A tag also needs a dated `CHANGELOG.md` heading. Tagging and publishing are the maintainer's.
- Which number comes next, and the steps of a release: "Version numbers" in `CONTRIBUTING.md`. In short, before 1.0:
  only fixes → patch, anything else a user notices → minor.
- CI on pull requests and pushes to `main` (`.github/workflows/tests.yml`): pytest on Linux, Windows and macOS (without UTF-8 mode: always
  pass `encoding="utf-8"`), ruff and mypy, frontend with `gen:api` diff and Playwright, cargo fmt/clippy/test, audits.
- `.github/workflows/desktop.yml` builds the installers on a `v*` tag; the two `*-shots.yml` run by hand.
- Third-party actions are pinned to commit SHAs. The Rust version in the workflow equals
  `desktop/src-tauri/rust-toolchain.toml`.
- Non-Python package data ships through `--collect-data=yomiflow` in `desktop/sidecar/build.py`.
- A new bundled dependency needs a licence text (`desktop/licenses/`), or `desktop/scripts/third_party_licenses.py` fails.

Scripts (`scripts/` repo-wide, `desktop/scripts/` for the app; the `pre-push` hook runs the public-tree scan)
- `scripts/public_snapshot.py`: `ALLOW` list of the public tree and `scan` (secrets, private words, links to
  docs or ADRs that do not ship). A new top-level or `docs/` file must be added to `ALLOW`
- `.github/workflows/ci_apt_install.sh`: how the test and desktop workflows install Ubuntu packages, never
  `apt-get` directly (a slow mirror used up the job's time)
- `desktop/scripts/release_manifest.py`: checksums and the updater manifest
- `desktop/scripts/openapi.py`: `schema`
- `desktop/scripts/e2e_server.py`: sidecar with the echo model for Playwright
- `desktop/scripts/smoke.py`: built app starts, talks to the sidecar, leaves no orphan

Benchmarks (`bench/run_bench.py`, `bench/blind_pack.py`) cost money: only when a human asks, on a copy of the data.
Output stays in the gitignored `bench/out/`; only aggregate tables go to `docs/BENCHMARK.md`.

Tests: `tests/contract/`.
