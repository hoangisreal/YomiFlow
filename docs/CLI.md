# Command line

`yomiflow <command>` works on the same library as the app. Automatic mode, the model comparison, resetting and arranging
the bookshelf are in the app only. What automatic mode does after translating (pronoun fix, editing, AI review) is one
command each here; `run` does import, Phase 1, translation and export. `yomiflow <command> --help` lists every argument. Scripts and coding agents should also read [`agents/SKILL.md`](agents/SKILL.md): exit codes, `--json` output
and the commands not shown here.

Needs **Python ≥ 3.14** and [`uv`](https://docs.astral.sh/uv/). From a clone of the repository:

```bash
uv sync
uv run yomiflow providers                          # each step's model and where its key comes from
uv run yomiflow secrets setup                      # choose where keys are kept
uv run yomiflow run book.epub --series "My Series" # import → Phase 1 → translate → export; rerun to resume
```

## Paid commands
In a terminal a paid command asks once before it calls a model, with an estimate (when there is one) and the spending
cap. `--yes` or `--budget 5` skips the question; a script without a terminal must pass one of them. `--dry-run` runs
the whole thing with a fake model and costs nothing.

## Step by step
```bash
uv run yomiflow inspect book.epub                      # show chapters, scenes and segments; writes nothing
uv run yomiflow import book.epub --series "My Series"  # add to the library
uv run yomiflow estimate 1                             # cost and time
uv run yomiflow prescan 1                              # Phase 1: build the notebook
uv run yomiflow approve 1                              # mark the notebook as reviewed
uv run yomiflow translate 1 [--chapters 1 2 3]         # Phase 2; rerun to resume
uv run yomiflow qa 1                                   # check, print the inbox
uv run yomiflow fix-pronouns 1                         # redo lines with address warnings
uv run yomiflow refine 1 [--mode session|editor|both]  # editing pass that returns only changes
uv run yomiflow review 1                               # AI review: settle findings and score the volume
uv run yomiflow review 1 --no-editor --read whole      # … and list every wrong line instead of a score
uv run yomiflow export 1 -o out.epub                   # Vietnamese EPUB
uv run yomiflow export 1 --bilingual                   # with the original paragraph above each translation
```

## Series, notebook, backup
```bash
uv run yomiflow estimate --series "My Series"          # per volume and in total
uv run yomiflow queue "My Series" --series-budget 3    # volume by volume, with a cap for the series (USD)
uv run yomiflow reimport 1 [fixed.epub]                # read the EPUB again, keep translations and hand edits
uv run yomiflow bible 1 -o bible.json                  # export the notebook
uv run yomiflow bible-import 1 bible.json              # import it; refused if the notebook changed since the export
uv run yomiflow bible 1 --share -o shared.json         # the notebook for somebody else: no quotes from the book
uv run yomiflow bible-import 1 shared.json --merge     # add what a shared one has and yours lacks; yours is kept
uv run yomiflow bible-suggest 1 "Rin calls Tom anh"      # paid: a model proposes changes
uv run yomiflow bible-suggest 1                        # free: that answer again, with its id
uv run yomiflow bible-suggest 1 --apply --proposal ID  # free: save it, all but deletions
uv run yomiflow backup                                 # back up the database
```

## Serving
- `yomiflow serve` opens the token-protected local API (`/api/v1`) for scripts, or for the UI in a browser.
- `yomiflow share` lets KOReader or Moon+ Reader download exported books over home Wi-Fi (OPDS): read-only, behind a
  PIN, until you stop it.

## Options and configuration
Global options go before the command: `--model provider:model`, `--all-models provider:model`, `--budget 5`,
`--concurrency 4`, `--thinking off|low|medium|high`, `--data-dir <dir>`, `--dry-run`, `--json`.

`config.toml` goes in the config folder: `~/.config/yomiflow/` on Linux, `%LOCALAPPDATA%\YomiFlow\` on Windows,
`~/Library/Application Support/YomiFlow/` on macOS. [`config.example.toml`](../config.example.toml) explains every key.

```toml
[models]
prescan_map = "deepseek:deepseek-flash"
prescan_reduce = "deepseek:deepseek-v4-pro"
translate = "agy:gemini-4-neon-medium"   # or "codex-cli:default", "ollama:<model>"
fallback = "none"

[effort]                # how hard each step thinks: off, low, medium, high
prescan_reduce = "medium"
review = "medium"

[run]
budget_usd = 5.0   # cap per volume
```

`--thinking` sets one level for translating, editing and the AI review of that run, over `[effort]`; reading ahead keeps
its own.

API keys are refused in this file. They are looked up in this order: environment variable → `api_key_cmd`
(`secret-tool`, `pass`, `op read`…) → the app's secret store → `.env`.
