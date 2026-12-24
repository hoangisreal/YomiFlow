@AGENTS.md

Claude Code specifics:
- Each folder's `CLAUDE.md` imports its `AGENTS.md`, which then loads when you open a file there.
- `.claude/rules/local-*.md` (if present) are the maintainer's private, gitignored notes; never commit them.
- Small edits: the Edit tool. Bulk edits may use a script that fails when a pattern is not found exactly once; read the
  `git diff` before committing.
