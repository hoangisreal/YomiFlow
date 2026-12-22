# YomiFlow — guide for contributors and coding agents

YomiFlow is a local tool that translates English light-novel EPUBs into Vietnamese EPUB 3 with an LLM. It keeps
the original book shell (CSS, images, TOC), aims for published-quality prose, and keeps Vietnamese forms of
address (`tôi/cậu`, `anh/em`, …) consistent across a whole series. This file is the canonical instruction set for
any coding agent (Claude Code, Codex, Cursor, Copilot…); `CLAUDE.md` only points here.

## Commands (always through uv / pnpm)
```bash
uv sync
uv run pytest -q                                   # never touches the network: LLMs are mocked
uv run ruff format . && uv run ruff check --fix .  # lines ≤ 100
uv run mypy                                        # strict, src + tests
uv run yomiflow --help                             # every CLI command; --dry-run echoes, --json for agents
pnpm --dir desktop/app install
pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test
pnpm --dir desktop/app build                       # e2e: pnpm --dir desktop/app e2e (Playwright)
```
CLI contract for agents driving YomiFlow (JSON output, exit codes, paid commands): `docs/agents/SKILL.md`.
How the pieces fit: `docs/ARCHITECTURE.md`. Why they are built this way: `docs/adr/` (code comments cite
`ADR-NNNN`); to change a decision, update its ADR in the same pull request.

## Layout
- `src/yomiflow/cli.py` → `services.py` (use cases shared by CLI and API) · `pipeline.py` (one-button run) ·
  `project.py` (import/export/preview) · `config.py` (`config.toml` + `[run]` keys).
- `formats/` (TXT/DOCX/MOBI/AZW3/FB2 → EPUB, Calibre as an external process) · `epub/` (DOM, CSS, fonts,
  `style.py`, cover) · `segment/` (placeholder skeleton, `PIPELINE_VERSION`) · `source_lang.py` (`en`/`ja`) ·
  `store/` (SQLite: `repo.py`, numbered `migrations/`).
- Phase 1 `prescan/` + `bible/`: series notebook (characters, relationships, address rules in `xungho.toml`,
  glossary). `align/` (reference EPUB/TXT alignment & learn). Phase 2 `translate/` (`prompt.py`, `engine.py`,
  `parse.py`, `reviewer.py`), then `qa/` checks and refine/review passes.
- `llm/`: provider profiles (`profiles.py`, `catalog.py`), API adapters (incl. `anthropic.py`, `batch.py`),
  subscription agents (`acp.py`, `cli.py`), key resolution (`keys.py`); `secrets/`: OS keyring / password vault.
- `web/`: FastAPI `/api/v1` + SSE (`api_v1.py`, `jobs.py`, `guards.py`); `web/app.py` wraps them with loopback
  guards for `yomiflow serve`, and `sidecar.py` serves the same routes to the desktop app. No server-rendered UI.
- `desktop/app/` React + TypeScript (TanStack Router/Query, i18next, Tailwind) · `desktop/src-tauri/` Tauri 2 shell
  that starts the Python sidecar (token over stdin) · `desktop/sidecar/` PyInstaller build · `desktop/scripts/`.
- `tests/` (helpers in `tests/support/`: synthetic EPUBs from `epub_builder.py`, `yf_helpers.py`) · `bench/` (paid benchmarks).
- Path-scoped rules for each area live in `.claude/rules/*.md`; read the one matching the files you touch.
- `scripts/`: repo-wide maintainer tools (version bump, public-snapshot scan, `pre-push` hook).

## Invariants (breaking one = stop and ask)
- Hand-edited translations (`human_locked`) are never overwritten: every write goes through the `store` guard.
- The model never sees raw XHTML: text goes through placeholders and a validator before the DOM is touched;
  EPUBs are edited in place on the original DOM, never rebuilt from text.
- Never commit copyrighted book text, names or covers, not even in tests: fixtures are generated in code.
- Tests never call the network (`MockProvider`). Commands that spend money or subscription quota run only when
  the human asks, on a copy (`--data-dir`), with `--budget`.
- Paid use cases run under `services.volume_lock` / `@_locked` and take their budget from `volume_budget`.
- Providers: first-party APIs via `llm/profiles.py` + `config.toml`; no OpenRouter `:free` models; subscription
  tools only by launching the vendor's own binary, never by reading or reusing its tokens.
- API keys only through `llm/keys.py` (env → `api_key_cmd` → secret store → `.env`): never in config, argv, logs,
  error messages or commits.
- Changing segmentation output bumps `PIPELINE_VERSION`; changing a prompt bumps its version constant
  (`p1-v*` map, `red-v*` reduce, `p2-v*` translate, `ref-v*` refine, `rev-v*` review, `redo-v*` redo,
  `res-v*` resolve, `cons-v*` consistency, `aud-v*` audit, `pf-s-v*` standalone fix, `lrn-v*` learn).
- The app version lives in eight files (Python, npm, Cargo, both lockfiles): change it only with
  `uv run python scripts/set_version.py X.Y.Z`, then regenerate the OpenAPI snapshot.

## Code conventions
- Python 3.14, mypy strict (tests too), pydantic at module/LLM boundaries; stdlib `sqlite3` with parameterised
  queries; migrations are new numbered SQL files, never edits of committed ones.
- `logging`, not `print`, in library code; typed exceptions, never swallowed; comments explain *why*.
- An error a user can see gets a stable code: `raise coded(SomeError("câu tiếng Việt"), "snake_code", name=…)`
  (`yomiflow/errors.py`) plus `errors.snake_code` in both languages of `desktop/app/src/i18n.ts`; a test checks.
- New CLI command: parser + `_name` handler + dispatch table. New subpackage: add it to `SUBPACKAGES` in
  `tests/test_smoke.py`. New `[run]` key: `RUN_KEYS` and a `Settings` field in `config.py`.
- No new dependencies without discussing them in an issue first.
- Code copied from MIT/Apache projects: credit the source at the top of the file and in `THIRD_PARTY_NOTICES.md`;
  GPL or unlicensed projects: learn ideas only.

## Desktop app rules
- The shipped CSP is `style-src 'self'`: no inline `style={{…}}` and no injected `<style>`; use Tailwind classes
  and the design tokens in `desktop/app/src/index.css`.
- Every user-visible string goes through `desktop/app/src/i18n.ts` (Vietnamese and English).
- The API contract is snapshotted: after changing `/api/v1` run
  `uv run python desktop/scripts/openapi.py desktop/app/openapi.json` and `pnpm --dir desktop/app gen:api`.
- To run the shell from source, see `CONTRIBUTING.md` (sidecar build or `YOMIFLOW_SIDECAR_PYTHON`).

## Workflow
- Bugs: write a test that fails first, then fix. Keep diffs small and single-purpose; commit messages say *why*.
- Architectural changes (pipeline, prompts, providers, storage format) start as an issue, not a pull request.
- Quality of translations is judged blind (side-by-side, model hidden), never by the author of the change.
