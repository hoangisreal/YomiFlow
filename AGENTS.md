# YomiFlow — guide for coding agents and contributors

A local tool that translates English (or Japanese) light-novel EPUBs into Vietnamese EPUB 3 with an LLM: it keeps
the original book shell and keeps Vietnamese forms of address (`tôi/cậu`, `anh/em`…) consistent across a series.
This file is canonical for every coding agent; `CLAUDE.md` only imports it.

## Find the place without reading the repo
1. Take your area from the table and read its rule file: about a screen of rules plus a map *file → symbols*.
   Claude Code loads it by itself once you open a matching file; other agents open it themselves.
2. Open only the region you need: `grep -n "def export_volume" src/yomiflow/project.py`, then read from that line.
   Outline of a Python module: `grep -nE '^(    )?(async )?(def|class) |^[A-Z_]+ *=' FILE`.
3. Never read whole, always grep then a range: `services.py`, `cli.py`, `project.py`, `translate/engine.py`,
   `translate/prompt.py`, `store/repo.py`, `prescan/phase1.py`, `web/api_v1.py`, `web/jobs.py`, `qa/checks.py`,
   `epub/book.py` (all in `src/yomiflow/`), `locales/vi.ts`, `locales/en.ts`, `pages/Volume.tsx` (in
   `desktop/app/src/`).
4. Generated, never open or hand-edit: `desktop/app/openapi.json`, `desktop/app/src/api/schema.d.ts` (one type:
   `grep -n -A20 " JobRow: {"`), `uv.lock`, the pnpm and Cargo lockfiles. Skip `desktop/licenses/`.

| Touching | Rule file in `.claude/rules/` | ADRs |
|---|---|---|
| `epub/` `segment/` `formats/` `project.py` `source_lang.py`: import, export | `epub-segment.md` | 0001 0002 0007 0018 0019 0022 |
| `qa/`: findings, false positives | `qa.md` | 0007 |
| `translate/`: prompts, engine, refine, AI review | `translate.md` | 0005 0006 0014 0023 |
| `prescan/` `bible/` `align/`: Phase 1, notebook, address terms | `notebook.md` | 0003 0004 0017 |
| `llm/` `secrets/`: providers, keys, prices | `llm-providers.md` | 0008 0009 0010 |
| `services.py` `pipeline.py` `cli.py` `config.py` `estimate.py` | `services-paid.md` | 0012 0013 0020 |
| `store/`: queries, migrations | `store-sqlite.md` | 0001 0007 |
| `web/` `sidecar.py`: `/api/v1`, jobs, SSE, OPDS | `web-api.md` | 0011 0016 0021 |
| `desktop/app/` `desktop/src-tauri/`: React UI, shell | `desktop-ui.md` | 0013 |
| Version, CI, installers, `scripts/`, `desktop/scripts/`, `bench/` | `release-ci.md` | 0013 0015 |
| `tests/` (mirrors `src/yomiflow/` by area) | `testing.md` | |

On demand only: terms and data flow `docs/ARCHITECTURE.md` · why a decision was made `docs/adr/` (one record, the
one cited as `ADR-NNNN`) · driving the CLI as a tool (`--json`, exit codes) `docs/agents/SKILL.md`.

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
- The app version lives in eight files: change it only with `scripts/set_version.py` (`release-ci.md`).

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
- Symbols, files, tables or commands renamed: `tests/contract/test_agent_docs.py` names the doc line to update.
