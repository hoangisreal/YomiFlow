# YomiFlow — guide for coding agents and contributors

A local tool that translates English and Japanese light-novel EPUBs into Vietnamese EPUBs with an LLM: it keeps
the original book shell (an EPUB 2 stays EPUB 2) and keeps Vietnamese forms of address (`tôi/cậu`, `anh/em`…) consistent across a series.
This file is canonical for every coding agent; each `CLAUDE.md` only imports the `AGENTS.md` beside it.

## Find the place without reading the repo
1. Take your folder from the table and read its `AGENTS.md` first: rules plus a map *file → symbols* of every
   source file there. Claude Code loads it when you open a file there; other agents open it themselves.
2. Open only the region you need: `grep -n "def export_volume" src/yomiflow/usecases/library/export.py`, then
   read from that line.
3. Never read whole, always grep then a range: `src/yomiflow/engines/translate/prompt.py`, `locales/vi.ts`,
   `locales/en.ts`, `pages/pages.test.tsx` (in `desktop/app/src/`).
4. Generated, never open or hand-edit: `desktop/app/openapi.json`, `desktop/app/src/api/schema.d.ts` (one type:
   `grep -n -A20 " JobRow: {"`), `uv.lock`, the pnpm and Cargo lockfiles. Skip `desktop/licenses/`.

| Folder with an `AGENTS.md` | What is there | ADRs |
|---|---|---|
| `src/yomiflow/` | layers, import and export, pipeline, settings, estimate, sidecar | 0001 0011 0024 |
| `interfaces/`: `cli/` `web/` | command line · `/api/v1`, jobs, SSE, OPDS | 0011 0012 0016 0021 0028 |
| `usecases/`: `services/` | use cases | 0013 0020 0028 |
| `engines/` | Phase 1, reference translation | 0003 0017 |
| `engines/`: `translate/` `qa/` | prompts, engine, refine, AI review · checks, false positives | 0005 0006 0007 0014 0023 |
| `content/` | EPUB in and out, segments, placeholders, input formats | 0001 0002 0018 0019 0022 |
| `content/`: `bible/` | notebook, address terms | 0003 0004 |
| `infra/` | providers, prices, API keys, operating system | 0008 0009 0010 0027 |
| `infra/`: `store/` | queries, migrations | 0001 0007 |
| `desktop/` | Tauri shell, frozen sidecar, installers | 0011 0013 |
| `desktop/app/` `desktop/app/src/` `pages/` `lib/library/` | React UI: rules · shared code · screens · bookshelf | 0013 0028 |
| `scripts/` | version, CI, scan before a push, benchmarks | 0013 0015 |
| `tests/` | mirrors `src/yomiflow/` by area | |

Layer folders are in `src/yomiflow/`; imports go down them only (ADR-0024). On demand only: terms and data flow
`docs/ARCHITECTURE.md` · why a decision was made `docs/adr/` (the one cited as `ADR-NNNN`) · driving the CLI as a tool
`docs/agents/SKILL.md`.

## Commands
```bash
uv sync
uv run pytest -q tests/engines/qa                          # one area; no path = everything. Never touches the network
uv run ruff format . && uv run ruff check --fix . && uv run mypy  # lines ≤ 100; strict, every .py file
uv run yomiflow --help                             # --dry-run = offline echo model, --json for agents
pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test
```

## Testing
The pull request says which tiers ran and which did not. Details: `tests/AGENTS.md`, `desktop/app/AGENTS.md`.
1. Every edit: pytest of the area, mypy, ruff; for the UI also typecheck, lint, Vitest.
2. Every pull request: all Python tests. UI or `/api/v1` touched: the whole e2e suite on your machine before the
   push; a flow new to the user has an e2e test through it.
3. Layout changed: run the `ui-shots` workflow on the branch, open the pictures and look, link the run.
4. Release: the main flows in the packaged native app, and one real translation (ask the owner first).
Green in Chromium proves nothing for macOS and Linux: the app runs on WebKit there.

## Invariants (breaking one = stop and ask)
- Hand-edited translations (`human_locked`) are never overwritten: every write goes through the `store` guard. Only a
  reset the reader ticked and confirmed removes them, after a backup, and undoing an "apply all" of
  review suggestions gives back the lines it locked and nobody touched since (ADR-0007).
- The model never sees raw XHTML: text goes through placeholders and a validator before the DOM is touched;
  EPUBs are edited in place on the original DOM, never rebuilt from text.
- Never commit copyrighted book text, names or covers, not even in tests: fixtures are generated in code.
- Tests never call the network. Commands that spend money or subscription quota run only when the human asks, on a
  copy (`--data-dir`), with `--budget`. Paid use cases run under the volume lock with a budget from `volume_budget`.
- Providers: first-party APIs or user-configured profiles; no OpenRouter `:free` models; subscription tools only by
  launching the vendor's own binary, never by reading or reusing its tokens.
- API keys only through `llm/keys.py`: never in config, argv, logs, error messages or commits.
- Changed segmentation output bumps `PIPELINE_VERSION`; a changed prompt bumps its version constant.
- The app version lives in eight files: change it only with `scripts/set_version.py`.

## Conventions
- Python 3.14, mypy strict, pydantic at module/LLM boundaries; `logging`, not `print`, in library code; typed
  exceptions, never swallowed; comments explain *why*.
- An error a user can see: `raise coded(SomeError("câu tiếng Việt"), "snake_code", name=…)` (`errors.py`)
  plus `errors.snake_code` in `locales/vi.ts` and `locales/en.ts` (app); a test checks.
- No new dependency, and no architectural change (pipeline, prompts, providers, storage format), without an issue
  first. To change a decision, update its ADR in the same pull request.
- Code copied from MIT/Apache projects: credit it at the top of the file and in `THIRD_PARTY_NOTICES.md`; GPL or
  unlicensed projects: learn ideas only.
- Bugs: a test that fails first, then the fix. Small single-purpose diffs; commit messages say *why*.
- New or renamed file, symbol, table, command: update the folder's `AGENTS.md` (`tests/contract/` names the line).
