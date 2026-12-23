# Contributing to YomiFlow

Thanks for helping! Bug reports, translation-quality reports (without copyrighted text), fixes and docs are all
welcome. By contributing you agree your work is licensed under AGPL-3.0-or-later.

## Setup
- Python ≥ 3.14 with [uv](https://docs.astral.sh/uv/): `uv sync`
- Node 24 (as CI) with pnpm (version pinned in `desktop/package.json`):
  `pnpm --dir desktop install && pnpm --dir desktop/app install`
- Rust stable + the [Tauri 2 prerequisites](https://v2.tauri.app/start/prerequisites/) for the desktop shell.
- Agent and contributor guide (layout, invariants, conventions): `AGENTS.md`.

## Run the desktop app from source
The shell starts the Python backend as a sidecar. In debug builds it can run it straight from your uv venv:
```bash
mkdir -p desktop/sidecar-dist/yomiflow-sidecar        # bundle resource must exist, even empty, in dev
uv run python desktop/scripts/third_party_licenses.py # bundle resource: licences of every dependency
pnpm --dir desktop/app dev                            # terminal 1: Vite on :5173
YOMIFLOW_SIDECAR_PYTHON="$PWD/.venv/bin/python" pnpm --dir desktop tauri dev   # terminal 2
```
On Windows use `.venv\Scripts\python.exe`. To test the frozen sidecar like a release does, build it once with
`uv run --group build python desktop/sidecar/build.py` and drop `YOMIFLOW_SIDECAR_PYTHON`.

## Checks (run before a pull request)
```bash
uv run pytest -q                      # never touches the network: LLMs are mocked
uv run ruff format . && uv run ruff check .
uv run mypy                           # strict, src + tests
pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test
```
The API contract is snapshotted: after changing `/api/v1`, run
`uv run python desktop/scripts/openapi.py desktop/app/openapi.json` and `pnpm --dir desktop/app gen:api`.

## Rules that keep the product safe
- Hand-edited translations (`human_locked`) must never be overwritten; every write goes through `infra/store/repo.py`.
- The model never sees raw XHTML: text goes through placeholders and a validator before touching the DOM.
- **Never commit copyrighted book text**, not even in tests: fixtures are generated in code
  (`tests/support/epub_builder.py`).
- API keys only through `llm/keys.py`; never in config, arguments, logs or commits.
- Changing segmentation output bumps `PIPELINE_VERSION`; changing a prompt bumps its version constant.
- For anything architectural (pipeline, prompts, providers, storage), open an issue to discuss it
  before sending code.

## Pull requests
Small, focused changes with a test that fails before the fix. Explain *why* in the description.
A change a user can notice adds a line to `CHANGELOG.md` under `[Unreleased]`, in the section that fits: Added,
Changed, Deprecated, Removed, Fixed or Security.

## Version numbers
[Semantic Versioning](https://semver.org), read off the `[Unreleased]` section: the biggest change in it decides.

| Next version | When `[Unreleased]` holds |
|---|---|
| Patch, `0.2.0` → `0.2.1` | only Fixed and Security: nothing to learn, nothing to change |
| Minor, `0.2.1` → `0.3.0` | anything under Added, Changed, Deprecated or Removed |
| Major, `1.4.0` → `2.0.0` | from 1.0 on, a break of the promise below; until then a break is a minor version, and its changelog line starts with **Breaking:** and says what to do |

- **The promise** covers what others build on: CLI commands, flags, exit codes and `--json` fields
  (`docs/agents/SKILL.md`), `config.toml` keys and environment variables, and the data folder, which a newer
  version always opens. It does not cover `/api/v1` (the app and its core ship together), Python modules, prompts
  or the wording of messages.
- **1.0.0** comes when that promise can be kept: no planned break of the CLI or the data folder, and installers
  tested by hand on Windows, macOS and Linux.
- Docs, tests, CI and refactoring alone do not make a release.
- A published version is never changed and its tag never moved: a bad release is followed by the next patch.
- Versions are plain `X.Y.Z`, no `-beta` (`scripts/set_version.py` says why).

To release (maintainer): `uv run python scripts/set_version.py X.Y.Z`, regenerate the API snapshot (see Checks),
rename `[Unreleased]` to `[X.Y.Z] — YYYY-MM-DD` under a new empty one, merge that as its own pull request, run the
`desktop` workflow by hand, then tag `vX.Y.Z`. The tag builds a draft release to review and publish.
