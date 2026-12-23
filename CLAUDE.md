@AGENTS.md

Claude Code specifics:
- Each folder's `CLAUDE.md` imports its `AGENTS.md`, which then loads when you open a file there.
- `.claude/rules/local-*.md` (if present) are the maintainer's private, gitignored notes; never commit them.
- Edit files with the Edit tool, not heredoc/Python patch scripts.
