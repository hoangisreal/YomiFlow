# ADR-0015: What becomes public is scanned before every push

**Status:** accepted (2026-12-13, amended 2026-12-29: the builder of the public tree is gone)

## Context
The project is developed in the public repository beside private notes (hand-offs, research, benchmark books), which
are gitignored. None of the books, translations or copyrighted names may ever reach it.

## Decision
- `scripts/public_snapshot.py [--rev SHA…]` checks every committed file of each commit. It fails on secrets, forbidden
  file types (books, databases), any file that links to a `docs/*.md` or cites an ADR that does not exist, and a word
  from the private word list (matched as a whole word or phrase). The list is `data/deny-words.txt` (or
  `--deny-words FILE`) and is required, unless `--no-deny-words`.
- The maintainer's `scripts/pre-push` hook (copied to `.git/hooks/`) runs it on every commit a push would publish,
  since history is public too, not only the tip. GitHub secret scanning with push protection backs it up.
- Until 2026-12 the repository was private, and the same script built a public tree from it through an allow-list.
  Nothing is copied any more, so that half was removed.
- Contributor and agent context is public and in English: `AGENTS.md` (canonical for every coding agent) at the root
  and in each source folder, a one-line `CLAUDE.md` beside each that imports it, and these ADRs. Nothing under
  `.claude/` ships (2026-12-23: the path-scoped `.claude/rules/` moved into those folders, so every agent finds
  them, not only Claude Code).
- Real books and their translations stay in `data/` and `bench/out/` (gitignored). Tests build synthetic EPUBs and
  use invented names; benchmarks publish only aggregate tables (`docs/BENCHMARK.md`).
- "Public" (run from source, preview banner) is separate from a release (installers tried on real systems).
