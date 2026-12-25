# `cli/` — the `yomiflow` command

## Rules
- Handlers parse and print; the work is in `services/`.
- Exit codes and `--json` shapes are a public contract (`docs/agents/SKILL.md`): add fields, never rename.
- A new paid command joins `PAID_COMMANDS` and that file; `_confirm_spend` then asks at a terminal (`run` asks by
  itself, after the import). Ctrl-C calls `LLMRunner.stop_calls`.
- New command: `build_parser`, a `_name` handler in its area's module, `_COMMANDS`, a line in SKILL.md.

## Files
- `app.py`: `main`, `_dispatch` (error → exit code), `_COMMANDS`, `settings_from`
- `parser.py`: `build_parser` (usage errors in Vietnamese)
- `spending.py`: `PAID_COMMANDS`, `_confirm_spend`, `_spends`
- `output.py`: `ExitCode`, `exit_code_for`, `_JsonOut`, `about_usd`, `exact_usd`, `cap_usd`
- `common.py`: helpers the handlers share · `log_setup.py`: console format
- `volumes.py`: inspect, import, list, status, reimport, remove, backup, estimate
- `translation.py`: run, queue, translate, retranslate (`_run`: import, prescan, translate, export)
- `notebook.py`: prescan, bible, approve, forms of address, style, reference
- `review.py`: QA, refine, AI review, replacement rules · `exports.py`: export and its warnings
- `connections.py`: providers, probe, chatgpt, secrets · `servers.py`: local API and OPDS

Tests: `tests/interfaces/cli/`. ADRs: 0012.
