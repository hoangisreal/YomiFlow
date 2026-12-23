# YomiFlow — guide for coding agents and contributors

A local tool that translates English (or Japanese) light-novel EPUBs into Vietnamese EPUB 3 with an LLM: it keeps
the original book shell and keeps Vietnamese forms of address (`tôi/cậu`, `anh/em`…) consistent across a series.
This file is canonical for every coding agent; each `CLAUDE.md` only imports the `AGENTS.md` beside it.

## Find the place without reading the repo
1. Take your folder from the table and read its `AGENTS.md` first: rules plus a map *file → symbols* of every
   source file there. Claude Code loads it when you open a file there; other agents open it themselves.
2. Open only the region you need: `grep -n "def export_volume" src/yomiflow/usecases/project.py`, then read from that
   line.
3. Never read whole, always grep then a range: `usecases/project.py`, `engines/translate/engine.py`,
   `engines/translate/prompt.py`, `infra/store/repo.py`, `engines/prescan/phase1.py`, `interfaces/web/api_v1.py`,
   `interfaces/web/jobs.py`, `engines/qa/checks.py`, `content/epub/book.py` (all in `src/yomiflow/`), `locales/vi.ts`,
   `locales/en.ts`, `pages/Volume.tsx`, `pages/Editor.tsx` (in `desktop/app/src/`).
4. Generated, never open or hand-edit: `desktop/app/openapi.json`, `desktop/app/src/api/schema.d.ts` (one type:
   `grep -n -A20 " JobRow: {"`), `uv.lock`, the pnpm and Cargo lockfiles. Skip `desktop/licenses/`.

| Folder with an `AGENTS.md` | What is there | ADRs |
|---|---|---|
| `src/yomiflow/` | layers, import and export, pipeline, settings, estimate, sidecar | 0001 0011 0024 |
| `interfaces/`: `cli/` `web/` | command line · `/api/v1`, jobs, SSE, OPDS | 0011 0012 0016 0021 |
| `usecases/`: `services/` | use cases | 0013 0020 |
| `engines/`: `translate/` `qa/` | prompts, engine, refine, AI review · checks, false positives | 0005 0006 0007 0014 0023 |
| `engines/`: `prescan/` `align/` | Phase 1 · reference translation | 0003 0017 |
| `content/`: `epub/` `segment/` `formats/` | EPUB in and out, placeholders, input formats | 0001 0002 0018 0019 0022 |
| `content/`: `bible/` | notebook, address terms | 0003 0004 |
| `infra/`: `store/` `llm/` `secrets/` | queries, migrations · providers, prices · keys | 0001 0007 0008 0009 0010 |
| `desktop/app/` `pages/` `components/` `lib/` | React UI (last three in `desktop/app/src/`) | 0013 |
| `desktop/src-tauri/` | Tauri shell | 0013 |
| `scripts/` `desktop/scripts/` | version, CI, installers, public tree, benchmarks | 0013 0015 |
| `tests/` | mirrors `src/yomiflow/` by area | |

Layer folders are in `src/yomiflow/`; imports go down them only (ADR-0024). On demand only: terms and data flow
`docs/ARCHITECTURE.md` · why a decision was made `docs/adr/` (the one cited as `ADR-NNNN`) · driving the CLI as a tool
`docs/agents/SKILL.md`.

## Commands
```bash
uv sync
uv run pytest -q tests/qa                          # one area; no path = everything. Never touches the network
uv run ruff format . && uv run ruff check --fix .  # lines ≤ 100
uv run mypy                                        # strict, src + tests
uv run yomiflow --help                             # --dry-run = offline echo model, --json for agents
pnpm --dir desktop/app install
pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test
```

## Invariants (breaking one = stop and ask)
- Hand-edited translations (`human_locked`) are never overwritten: every write goes through the `store` guard.
- The model never sees raw XHTML: text goes through placeholders and a validator before the DOM is touched;
  EPUBs are edited in place on the original DOM, never rebuilt from text.
- Never commit copyrighted book text, names or covers, not even in tests: fixtures are generated in code.
- Tests never call the network. Commands that spend money or subscription quota run only when the human asks, on a
  copy (`--data-dir`), with `--budget`.
- Paid use cases run under the volume lock with a budget from `volume_budget`.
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
- A new or renamed source file, symbol, table or command: update the folder's `AGENTS.md`
  (`tests/contract/test_agent_docs.py` names the line).
