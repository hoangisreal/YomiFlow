# `scripts/`, `.github/`, `bench/` — version, CI, scan before a push, benchmarks

## Rules
- The version lives in eight files. Change it only with `uv run python scripts/set_version.py X.Y.Z`, then
  regenerate the OpenAPI snapshot, which embeds it. A tag also needs a dated `CHANGELOG.md` heading. Tagging and
  publishing are the maintainer's. Which number comes next: `set_version.py --suggest`, by "Version numbers" in
  `CONTRIBUTING.md`.
- CI on pull requests and `main` (`.github/workflows/tests.yml`): pytest on Linux, Windows, macOS (always pass
  `encoding="utf-8"`), ruff, mypy, frontend with `gen:api` diff and Playwright, cargo fmt/clippy/test, audits.
- `.github/workflows/desktop.yml` builds installers: a `v*` tag makes a draft release, a run by hand only a test
  build ("Test builds" in `CONTRIBUTING.md`). The two `*-shots.yml` run by hand.
- Install Ubuntu packages only through `.github/workflows/ci_apt_install.sh`, never `apt-get` directly.
- Third-party actions are pinned to commit SHAs.
- A new bundled dependency needs a licence text (`desktop/licenses/`).
- Benchmarks cost money: only when a human asks, on a copy. Output stays in `bench/out/`; only aggregate tables go
  to `docs/BENCHMARK.md`.

## Files
- `set_version.py`: `set_version`, `versions`, `changelog_problem`, `suggest`
- `public_snapshot.py`: `committed_files`, `scan` (secrets, private words, books, links to docs that do not exist)
- `support_status.py`: `rows`, `problem` (lines of `docs/SUPPORT.md` whose real run is missing or outdated)
- `pre-push`: hook that scans every commit a push would publish
- `bench/run_bench.py`: `run_config`, `write_report` (same chapters, several models)
- `bench/parity/reference.py`: `inventory`, `freeze`, `Tape`, `replay`, `oracle` (v0.7.0 differential inputs)
- `bench/performance/measure.py`: `measure`, `sample`, `summary` (Linux, offline cold and warm runs)
- `bench/blind_pack.py`: `pack`, `series`, `evidence`, `plant`, `read_judge`, `interval`, `score` (blind judges list errors, the script counts
  the points; no new calls)
- `bench/consistency.py`: `measure`, `compare`, `figures` (quarterly counts, blind `--sample`; no calls)
- `bench/story_bench.py`: `read_story`, `import_translated`, `tokens`, `review` (every step on `bench/stories/*.txt`, written for
  this project with planted errors; format in `read_story`)
- `bench/token_report.py`: `load_report`, `format_markdown` (tokens and cost of finished calls)

Tests: `tests/tooling/`. ADRs: 0013, 0015.
