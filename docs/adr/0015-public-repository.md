# ADR-0015: The public tree is built from an allow-list and scanned before release

**Status:** accepted (2026-12-13)

## Context
The project is developed with private notes (task lists, hand-offs, research, benchmark books). None of the books,
translations or copyrighted names may ever reach the public repository.

## Decision
- `scripts/public_snapshot.py <dir>` builds the public tree from `git archive HEAD` through an allow-list; a
  more specific ALLOW entry wins over a general DENY. It refuses to finish when it finds secrets, forbidden file types
  (books, databases), any shipped file that links to a private `docs/*.md` or cites an ADR that does not exist,
  or a word from the private word list (matched as a whole word or phrase). The list is `data/deny-words.txt` (or
  `--deny-words FILE`) and is required: without it the script stops before writing, unless `--no-deny-words`.
- Once development moves to the public repo, no allow-list stands between a commit and the world (2026-12-17):
  `public_snapshot.py --scan-only --rev SHA…` runs the same checks on every committed file of each commit, and the
  maintainer's `scripts/pre-push` hook (copied to `.git/hooks/`) runs it on every commit a push would
  publish, since history is public too, not only the tip. GitHub secret scanning with push protection backs it up.
- Contributor and agent context is public and in English: `AGENTS.md` (canonical for every coding agent) at the root
  and in each source folder, a one-line `CLAUDE.md` beside each that imports it, and these ADRs. Nothing under
  `.claude/` ships (2026-12-23: the path-scoped `.claude/rules/` moved into those folders, so every agent finds
  them, not only Claude Code).
- Real books and their translations stay in `data/` and `bench/out/` (gitignored). Tests build synthetic EPUBs and
  use invented names; benchmarks publish only aggregate tables (`docs/BENCHMARK.md`).
- "Public" (run from source, preview banner) is separate from a release (installers tried on real systems).
