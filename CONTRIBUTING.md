# Contributing to YomiFlow

Thanks for helping! Bug reports, translation-quality reports (without copyrighted text), fixes and docs are all
welcome. By contributing you agree your work is licensed under AGPL-3.0-or-later.

## Start here
| To learn | Read |
|---|---|
| what the product does, its vocabulary and data flow | [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) |
| how a run works inside, what a change drags along, how to find a fault | [`docs/DEVELOPING.md`](docs/DEVELOPING.md) |
| triage, releases, regular work, incidents (maintainers) | [`docs/MAINTAINING.md`](docs/MAINTAINING.md) |
| the rules no change may break, and the conventions | [`AGENTS.md`](AGENTS.md), written for people as much as for coding agents |
| which file holds what | the `AGENTS.md` of the folder you work in |
| why something is the way it is | [`docs/adr/`](docs/adr/README.md): code cites a record as `ADR-0005` |

## Setup
- Python ≥ 3.14 with [uv](https://docs.astral.sh/uv/): `uv sync`
- Node 24 (as CI) with pnpm (version pinned in `desktop/package.json`):
  `pnpm --dir desktop install && pnpm --dir desktop/app install`
- Rust stable + the [Tauri 2 prerequisites](https://v2.tauri.app/start/prerequisites/), for the desktop shell only.

`uv run yomiflow --dry-run run book.epub --series "Test"` then takes a book through the whole pipeline with a fake
model: no key, no cost.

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

## Where to make a change
Paths without a top folder are in `src/yomiflow/`.

| To change | Open | Also |
|---|---|---|
| which pronouns a pair of characters gets | `content/bible/xungho.toml` | ADR-0004 |
| what the model is told | `engines/translate/prompt.py`, `engines/prescan/prompts.py` | bump the version constant; issue first |
| a check of the translation | `engines/qa/` | its name in `desktop/app/src/locales/` |
| how a book is read or cut into segments | `content/epub/`, `content/segment/` | bump `PIPELINE_VERSION` |
| the exported book | `usecases/library/export.py`, `content/epub/style.py` | |
| an AI provider | `infra/llm/profiles.py`, `infra/llm/catalog.py` | issue first; steps in `infra/AGENTS.md` |
| a command | `interfaces/cli/parser.py` and the module of its area | `docs/agents/SKILL.md` |
| the local API | `interfaces/web/routes/` over `usecases/services/` | API snapshot, see Checks |
| the database | a new file in `infra/store/migrations/`, queries in `infra/store/repo/` | never edit an old migration |
| a setting | `usecases/config.py` | `config.example.toml` |
| a screen or its wording | `desktop/app/src/pages/`, `desktop/app/src/locales/` | both languages |
| the window, updates, notifications | `desktop/src-tauri/src/` | |

## Checks (run before a pull request)
```bash
uv run pytest -q                      # never touches the network: LLMs are mocked
uv run ruff format . && uv run ruff check .
uv run mypy                           # strict, every .py file of the repo
pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test
```
What else to run, and when: "Testing" in [`AGENTS.md`](AGENTS.md).

The API contract is snapshotted: after changing `/api/v1`, run
`uv run python desktop/scripts/openapi.py desktop/app/openapi.json` and `pnpm --dir desktop/app gen:api`.

## Pull requests
- Small, focused changes with a test that fails before the fix. Explain *why* in the description.
- **Never commit copyrighted book text**, not even in tests: books are generated in code
  (`tests/support/epub_builder.py`).
- Open an issue before a new dependency or a change to the pipeline, prompts, providers or storage.
- A change a user can notice adds a line to `CHANGELOG.md` under `[Unreleased]`, in the section that fits: Added,
  Changed, Deprecated, Removed, Fixed or Security.

## Version numbers
[Semantic Versioning](https://semver.org), read off the `[Unreleased]` section: the biggest change in it decides.

| Next version | When `[Unreleased]` holds |
|---|---|
| Patch, `0.2.0` → `0.2.1` | only Fixed, Security, and Changed lines that start with **Performance:** or **Quality:**: nothing to learn, nothing to change |
| Minor, `0.2.1` → `0.3.0` | anything under Added, Deprecated or Removed, and any other Changed line, however small |
| Major, `1.4.0` → `2.0.0` | from 1.0 on, a break of the promise below; until then a break is a minor version, and its changelog line starts with **Breaking:** and says what to do |

- **Performance:** and **Quality:** are for the same feature working faster or better. If the reader has to do
  or expect something else, leave the marker out.
- `uv run python scripts/set_version.py --suggest` reads the section by this table and names the lines that
  decided (`--json` for scripts). It writes nothing, and exits 1 when a person has to look at the section first.
  The maintainer decides; a release under another number says why in its pull request.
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

## Test builds
To try a change before it is released, without making a release:

- **Maintainer**: run the `desktop` workflow by hand on the branch and choose the runners. Each one leaves an
  artifact such as `yomiflow-v0.4.0-1a2b3c4-run123456-Linux-X64`: the version it was made after, the commit and the
  run. It is kept for 3 days and never becomes a release or an update.
- **Volunteer**: signed in to GitHub, open the run, download the artifact for your system and unpack it. `PREVIEW.txt`
  says what it is. Do not open your real library with it: an older YomiFlow may not open it afterwards. Close
  YomiFlow, then start the test build with an empty data folder and books you may lose:
  - Linux: `chmod +x YomiFlow_*.AppImage`, then `YOMIFLOW_DATA_DIR="$HOME/yomiflow-test" ./YomiFlow_*.AppImage`
  - Windows (PowerShell): unpack `YomiFlow_*_Portable.zip`, then
    `$env:YOMIFLOW_DATA_DIR = "$HOME\yomiflow-test"; .\YomiFlow\YomiFlow.exe`. The `_Setup.exe` replaces the
    YomiFlow you have.
  - macOS: use another macOS user account. The first start has to be allowed in System Settings
    ([`docs/INSTALL.md`](docs/INSTALL.md)), and that start would open your real library.
- **Report** the name of the artifact, your system, what you did and what you saw. No books, keys or whole logs.

Settings and API keys are shared with the YomiFlow you have; only the library is separate.
