---
name: yomiflow
description: Translate English and Japanese light-novel EPUBs into Vietnamese EPUBs with the local `yomiflow` CLI. Use when asked to import, translate, check the status of, QA or export a light-novel volume, or to drive YomiFlow from a script. Covers the --json output contract, exit codes and the paid-command confirmation.
---

# Driving YomiFlow from an agent

YomiFlow runs on the user's machine and spends **their** API credit or subscription quota.
Never start a paid command without the user's go-ahead and a budget.

## Rules
- Always pass `--json`. Stdout then carries only JSON Lines: zero or more
  `{"event":"progress","fraction":0.42,"message":"…"}` lines, then exactly one
  `{"event":"result","ok":true,"exit_code":0,"command":"…","data":{…},"error":null}`.
  Human text goes to stderr. Parse the **last** line.
- Paid commands (`prescan`, `translate`, `retranslate-scene`, `retranslate-lines`, `bible-retranslate`,
  `bible-suggest`, `probe`, `fix-pronouns`, `refine`, `review`, `run`, `queue`, `reference <id> learn`) refuse to run off a terminal (exit 2,
  `ConfirmationRequired`) unless you pass `--budget USD` (cap per volume, already spent money counts)
  or `--yes` (use the configured budget). Prefer `--budget`. Output sent wholly to a file or pipe counts as no
  terminal. In a terminal without `--json` they ask
  `[y/N]` once instead; both flags skip the question, and anything but yes exits 2.
- `--dry-run` uses the offline `echo` model: free, no key, output is not a translation. Use it to
  check a pipeline end to end; a later real command reads ahead and translates again instead
  of reusing what the dry run only echoed.
- Nothing is interactive with `--json`: a locked secret vault is not unlocked for you (exit 6).
- Estimate first: `yomiflow --json estimate <volume_id>` returns cost/time per phase.

## Exit codes
| Code | Meaning | What to do |
|---|---|---|
| 0 | done | |
| 1 | other error (full disk, failed chapters in reading ahead…), or some segments failed or the AI review left chapters unscored or lines unread | read `error`; rerun the same command to resume |
| 2 | bad arguments/config, or paid command not confirmed | fix the call; ask the user for a budget |
| 3 | the series bible waits for review (`queue`) | ask the user to review, then `approve <id>` |
| 4 | the volume budget would be exceeded | ask the user to raise `--budget` |
| 5 | plan quota used up or no credit left | stop; tell the user |
| 6 | missing/rejected API key, signed out, secret store locked | tell the user to fix the connection |
| 7 | the input file is not a usable book (broken EPUB, unknown encoding → retry with `--encoding`, DRM, needs Calibre) | report the file |
| 130 | interrupted | rerun to resume (progress is checkpointed) |

## Typical flow
```bash
yomiflow --json import book.epub --series "Series name"        # data.volume_id
yomiflow --json import book.txt --series "S" --encoding cp1252  # TXT; MOBI/AZW3/FB2/DOCX/ODT/RTF need Calibre
yomiflow --json import ja.epub --series "S" --source-lang ja      # Japanese original (default: detected)
yomiflow --json estimate 1
yomiflow --json --budget 2 prescan 1                            # Phase 1: characters & pronouns
yomiflow --json bible 1 --review                                # pronoun pairs; needs_review first
yomiflow --json approve 1                                       # only after the user reviewed the bible
yomiflow --json --budget 2 translate 1                          # resumable; exit 1 = some segments failed
yomiflow --json qa 1                                            # data = list of issues
yomiflow --json --budget 2 review 1                             # optional AI review/resolve/audit (ADR-0023); null score = not scored; exit 1 = some chapters not scored (`--read whole`: lines not read), rerun
yomiflow --json export 1 -o "out.epub"                          # data.output; report untranslated, stale, mismatched > 0
yomiflow --json export 1 --bilingual                            # source above VI; "… (vi) (song ngữ).epub"
yomiflow --json status 1                                        # progress, cost, recent jobs, duplicate_series
```
`run <epub> --series "S"` chains import, prescan, translate and export; it does not fix pronouns, refine or stop for
a bible review. Whole series: `yomiflow --json --budget 5 queue "Series name"` (cap per volume; `--series-budget`
caps the series) stops with exit 3 at each volume whose bible needs review.

All other commands (`yomiflow <command> --help` for arguments):
- Look: `list`, `status`, `inspect <file>`, `estimate`, `qa`, `providers`.
- Library: `reimport` (re-segment, keeps translations), `remove` (archives), `restore`, `backup`.
- Translate a volume again from nothing, paid: `translate <id> --start-over keep` (or `reread`); hand edits
  stay. The same command goes on after a stop; `--fresh` does every line again.
- Fix a volume, paid: `fix-pronouns`, `refine`, `retranslate-lines`, `retranslate-scene`, `bible-retranslate`.
- Change the notebook in words, paid: `bible-suggest <id> "…"` proposes. Show the
  proposals first; `bible-suggest <id> --apply --proposal <proposal id>` then saves that answer, free.
- Notebook and wording, free: `bible-import`, `address-style`, `translator-notes`, `notebook`, `style`, `rules`,
  `replace`.
- Connections: `probe` (paid, one line), `secrets`, `serve` (local API), `share`.

Reference translation the user already has (their own file only; never download one):
`yomiflow --json reference 1 add vi.epub` (free: aligns paragraphs, the file stays local),
`yomiflow --json --budget 1 reference 1 learn` (paid: proposes names/terms/address with evidence; ask first,
excerpts go to the model provider), `yomiflow --json reference 1 examples --auto` (style examples for the prompt).

## Don't
- Don't read or print API keys or `.env` files; keys come from the user's secret store.
- Don't edit the database or the books under the data dir; use the commands.
- Don't loop on exit 4/5/6: they need the user.
- Don't run `share` unless the user asks: it opens the exported books to the local network (ADR-0016).
