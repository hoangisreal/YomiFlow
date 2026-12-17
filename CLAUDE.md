# YomiFlow — Claude Code

Read `AGENTS.md` at the start of every session: it is the canonical guide (layout, commands, invariants, code
conventions, desktop rules) shared by every coding agent.

Claude Code specifics:
- Path-scoped rules in `.claude/rules/*.md` load automatically when you touch matching files; follow them.
- `.claude/rules/local-*.md` (if present) are the maintainer's private, machine-specific notes; they are
  gitignored and never part of the public repository.
- Edit files with the Edit tool, not heredoc/Python patch scripts.
