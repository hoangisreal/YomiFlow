# ADR-0012: The CLI is scriptable: stable exit codes and `--json`

**Status:** accepted (2026-12-09)

## Decision
- Stable exit codes: 0 ok · 1 other error / failed segments · 2 usage, config or missing confirmation · 3 waiting
  for bible review · 4 over budget · 5 plan quota or credit exhausted (402) · 6 missing/invalid key, login or secret
  store · 7 broken input file · 130 Ctrl-C.
- `--json`: stdout carries only JSON Lines — `{"event": "progress", …}` for long commands, then exactly one
  `{"event": "result", "ok", "exit_code", "command", "data", "error"}`; human text goes to stderr. `--json` never
  prompts for the vault password (locked store → 6).
- Never prompt interactively without a TTY: a paid command (a model that needs a key or a plan) with non-TTY stdin
  requires `--budget` or `--yes`, else exit 2.
- At a TTY the same command asks once, on stderr, before its first paid call: the estimate (`prescan`, `translate`,
  `run`, `queue`) and the cap, then `tiếp tục? [y/N]`. Anything but yes, EOF included, spends nothing and exits 2
  (added 2026-12-22: before, a terminal run started spending at once). `run` imports first, which is free, so that
  there is a volume to estimate. `--yes`, `--budget` and `--json` skip the question; a run whose models are all free
  is never asked. When stdout and stderr are both redirected nobody can see the question: that counts as no
  terminal (exit 2), instead of waiting unseen.
- `queue <series>`: Phase 1 → stop at a volume whose bible is not approved (exit 3) → Phase 2; `--auto-approve` for
  unattended runs.
- A how-to for coding agents ships as an Agent Skill, `docs/agents/SKILL.md`. Exit codes and `--json` shapes are
  a public contract: add fields, never rename.
