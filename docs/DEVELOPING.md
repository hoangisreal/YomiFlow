# Developing YomiFlow

How the program behaves when it runs, what a change drags along with it, and how to find a fault. Read it once from
top to bottom before a first larger change; after that, use it as a lookup.

It does not repeat its neighbours: setup, checks and "to change X, open Y" are in
[`CONTRIBUTING.md`](../CONTRIBUTING.md), terms and the code map in [`ARCHITECTURE.md`](ARCHITECTURE.md), the files and
symbols of a folder in its `AGENTS.md`, reasons in [`adr/`](adr/README.md). Releases, support and incidents are in
[`MAINTAINING.md`](MAINTAINING.md). Paths without a top folder are in `src/yomiflow/`.

## 1. Your first hour
1. Set up as in `CONTRIBUTING.md`, then take a generated book through the whole pipeline with the fake model. It costs
   nothing and needs no key. Use a throwaway library: without `--data-dir` you work on your real one.
   ```bash
   mkdir -p /tmp/yf-dev
   uv run python -c "from pathlib import Path; from yomiflow.usecases.library.sample import write_sample
   write_sample(Path('/tmp/yf-dev')).rename('/tmp/yf-dev/book.epub')"
   uv run yomiflow --data-dir /tmp/yf-dev --dry-run run /tmp/yf-dev/book.epub --series "Test"
   uv run yomiflow --data-dir /tmp/yf-dev list
   ```
   Global options (`--data-dir`, `--dry-run`, `--budget`, `-v`) go **before** the command; `--json` and `--yes` may
   also follow it.
2. Look at what it left in `/tmp/yf-dev`: `yomiflow.db`, `books/`, `out/`, `logs/yomiflow.log`.
3. Follow one path through the code, in this order: `interfaces/cli/translation.py` → `usecases/services/translation.py`
   → `engines/translate/engine.py` → `engines/translate/scene.py` → `infra/llm/runtime.py`.
4. Run the tests of the area you will touch, for example `uv run pytest -q tests/engines/qa`.

## 2. What a run leaves behind, and what a rerun reuses
Read section 3 of `ARCHITECTURE.md` first: it has the data flow. Here is where the work is saved, and what decides
whether it is done again.

### Import and export (`usecases/library/`)
The EPUB is copied to `books/`, cleaned and cut before the database is touched; volume, chapters, scenes and segments
are then stored in one transaction.

**Import and export must cut the book the same way.** Export opens the original again, repeats the preparation and finds
each segment by (document, index, hash). A preparation step added to one and not to the other makes lines come out
untranslated.

### Phase 1 (`engines/prescan/phase1.py`)
Cast, map (per chapter) and reduce answers are checkpoints. The key holds the prompt version and the model, for reduce
also its input. A rerun reuses those that match, but the repair of address pairs after reduce can call the model again.
The merge never replaces what a person reviewed; a conflict becomes a proposal. When the map of a chapter failed, the others are kept, but the app does not go on to
translate with an incomplete notebook.

### Phase 2 (`engines/translate/`)
Three kinds of reuse are easy to confuse:

| Reuse | Where | Holds until |
|---|---|---|
| a finished scene is replayed, not asked again | `scene_turn` and settled lines | the lines are started over, reset or redone on purpose. **A changed prompt, model or notebook does not redo it** |
| a line comes from an earlier translation of the same source text | `translation_cache` | prompt version, model or context differ; used only if every line needed of the scene hits |
| the provider bills input as cached | at the provider | the start of the conversation differs by one byte. Check `llm_call.cache_hit_tokens`, do not assume it |

- One scene is not one call: it can be split into several requests to fit the output limit, split again when an answer
  is cut off, and repaired. `scene_turn` keeps the request and an answer put together from the stored lines, not a
  transcript.
- The run reads a frozen snapshot of the notebook. An edit made meanwhile counts from the next run;
  `retranslate_for_bible` redoes the scenes it concerns.
- Lines that still fail after the rescue pass stay in the inbox. The app's full runs go on with up to 5 lines or 2 % of
  the volume, whichever is more (`missing_allowed`), and stop before editing above that. A trial stops at the first.
  `yomiflow run` exports anyway and ends with exit code 1.

### Who starts it
| Started by | Runs in | Entry |
|---|---|---|
| a CLI command | the CLI process | `interfaces/cli/app.py`, `_COMMANDS` |
| a button in the app | a thread of the sidecar | `interfaces/web/jobs/kinds.py`, `job_fn` |
| "Translate this volume", step by step | the sidecar | `usecases/pipeline.py`, `run` |
| "Translate automatically" | the sidecar | `usecases/pipeline.py`, `run_auto` |

All of them end in the same functions of `usecases/services/`. `yomiflow run` is a shorter chain than the app's button:
it does not fix pronouns, refine or review.

## 3. Mechanisms you will meet everywhere
### Locks
| Lock | Protects | Notes |
|---|---|---|
| `locks/volume-<id>.lock` | a volume against two paid runs | across processes; the second one is refused (`volume_busy`), not queued |
| `locks/job-<id>.lock` | the truth of a `running` job row | a lock that can be taken means that nobody works on the job any more (usually the process died); the row is then closed |
| `yomiflow.db.migrate.lock` | a migration | the other process waits |

They are operating-system locks: a crash releases them. Deleting a lock file repairs nothing. `volume_lock` is not
re-entrant: a use case that already holds it calls the lock-free core (`redo_segments`), not another `@_locked` one.

### Money
`volume_budget` starts from everything already recorded for the volume. `LLMRunner` reserves the estimated cost without
cache before a call and settles it afterwards, also for refused and cut-off answers when the provider reports their
usage. Everything that runs at the same time must share one `Budget`, or each part gets the whole cap.

The cap has holes: a model without a known price reserves nothing and counts only if the provider reports the cost, and
a subscription counts as 0 USD, so its quota is not protected.

### Errors
The type of an exception decides what happens; its text never does.

| Type (`infra/llm/errors.py`) | What the run does |
|---|---|
| `TransientError`, `RateLimitError` | retried in `LLMRunner`, the only place that retries a failed connection. Repairing an unusable answer is something else and lives in the engines |
| `RefusalError`, `RequestRejectedError` | this scene may go to a model of another family. When the main model rejects three sessions (`PRIMARY_BREAKER`) before any success, the run stops; refusals do not count towards that |
| `AccountError` (key, credit, permission) | switches to the next model of the user's own route, else stops; never to the refusal fallback |
| `NetworkDownError` | the app ends the job as `cancelled` with outcome `network_down`; run it again to go on |
| `BudgetExceededError` | the app ends the job as `failed` with outcome `budget` (a series: `queue_budget`); finished scenes are kept |
| other `FatalProviderError` | stops the run |
| `Cancelled` (`shared/errors.py`, not an `LLMError`) | the user stopped the run: not a failure |

An error a person can see is raised with `coded(…, "snake_code", …)`. The app shows its own sentence for the code, the
CLI shows the Vietnamese text of the exception.

### Stop, and stop now
The Stop button sets an event named `cancel`, from another window through the database. It is cooperative: every chapter
at work finishes its current scene, repairs included, so it can take minutes. In Phase 2, Ctrl-C sends no further request
and saves the answers in flight; do not assume that of every command. A new long loop must look at `cancel`.

### Text that is also an interface
Four texts are read back by other code. Changing one without the other breaks silently or in one language only:

| Text | Read by |
|---|---|
| progress lines (`"cảnh 3/12"`, `"2/5 Dịch: …"`) | `desktop/app/src/lib/jobs/progress.ts` and `lib/jobs/monitor.ts` |
| QA messages stored in `qa_issue` | `desktop/app/src/lib/text/issueText.ts`; also how a dismissed finding is recognised |
| first line of a system prompt (`TASK: map`) | `echo_reply` (dry run) and `translator_responder` (tests) |
| refusal reasons in `translation_attempt.error` | `refine_pushback` in `engines/qa/`, `_REASONS` in `services/monitor.py` |

### Events
The `event` table holds what has no column: checkpoints, approvals, reviews, exports, volume settings. "Is the notebook
approved?" is answered by comparing events: `bible.approved` must be newer than `prescan.done` and
`bible.review_needed`. Look there before you add a column.

## 4. The app side
```
page ── api() + unwrap ──▶ /api/v1 ──▶ services/
  ▲                            │ a long task: POST …/jobs answers {job_id, already_running}
  └── query refreshed ◀── JobsProvider ◀── SSE /api/v1/events ◀── job table, read every 0.5 s
```
- `lib/desktop/sidecar.ts` learns the port and the token from the shell. The token stays in memory.
- There is one event stream for the whole app, in `components/JobsProvider.tsx`. When a job ends it
  refreshes queries whose key starts with `['volume', id]` or `['volumes']`, and that job's log and calls. Data under
  another key goes stale unless you refresh it yourself.
- Because the stream reads the table, the app also shows jobs of another window. A plain CLI command makes no `job` row.
- WebKitGTK (Linux) differs from Chromium in file drops, speed and rendering: Playwright passing does not prove the
  Linux app works.

## 5. What a change drags along
"Where to make a change" in `CONTRIBUTING.md` and the rules in the folder's `AGENTS.md` come first. These are the links
they do not show:

| You change | Easy to forget |
|---|---|
| a cast or map prompt | the version bump makes users pay again whenever they read a volume ahead again |
| how text is cut into segments | besides `PIPELINE_VERSION`: export must still find the lines of books imported before |
| the database | whether the new data must survive a reimport (`carry_translation` and its neighbours) or a reset |
| a CLI command that calls a model | `PAID_COMMANDS` covers whole commands only; a paid subcommand goes into `_paid`. Then `_spends` and `_spend_estimate`, all in `interfaces/cli/spending.py`. Test it without a terminal, `--yes` or `--budget`: it must refuse |
| a job kind | besides the steps in `interfaces/web/AGENTS.md`: `start_checked` for what it needs before it starts, and the cost question in the app |
| any step that calls a model | `usecases/estimate.py` and `usecases/planning.py`, or the question before the run names too low a price |
| a setting | saved, but never read by the use case: test it through the CLI or the API |

## 6. Finding a fault
### Where to look first
| Symptom | Look at |
|---|---|
| a run stopped or failed | `job.outcome`, and in `job.outcome_data` the fields `error_code`, `at_step`, `at_model`; then `job_log` |
| a line stays untranslated | `translation_attempt.error` of the segment, then `bad_reply` |
| a run is slow or expensive | `llm_call`: attempts, reasoning tokens, cache hits, by `purpose` |
| resuming pays again | the `purpose` of the new calls, then the table in section 2: checkpoint, scene replay, line cache or provider cache |
| wrong pronouns | the edge in the notebook → the speaker notes of the line → `content/bible/xungho.toml` |
| lines are English in the exported book | the "stale" and coverage notices of the volume, then segment matching in `usecases/library/export.py` |
| "internal error" with a reference | search the reference in `logs/desktop.log` |
| the app does not start | the lines shown on the page (last stderr of the sidecar), then `logs/desktop.log` |
| works in development, not in the installed app | a file or module missing from the PyInstaller bundle, or a style the CSP drops |

### Reading a database
Always read-only, and on real books only numbers and codes: `translation`, `segment`, `bad_reply`, `translation_attempt`
and free text such as `job.message` can hold the book. Set `DB` to the path and `1` to the volume.
```bash
sqlite3 "file:$DB?mode=ro" "SELECT id, kind, status, outcome, outcome_data ->> 'error_code', outcome_data ->> 'at_step'
  FROM job ORDER BY id DESC LIMIT 5"
sqlite3 "file:$DB?mode=ro" "SELECT purpose, COUNT(*) calls, SUM(attempts) tries, ROUND(SUM(cost_usd), 4) usd,
  SUM(cache_hit_tokens) hit, SUM(input_tokens) input, SUM(reasoning_tokens) reasoning, SUM(error IS NOT NULL) errors
  FROM llm_call WHERE volume_id = 1 GROUP BY purpose"
sqlite3 "file:$DB?mode=ro" "SELECT purpose, COUNT(*) FROM bad_reply WHERE volume_id = 1 GROUP BY purpose"
sqlite3 "file:$DB?mode=ro" "SELECT code, severity, COUNT(*) FROM qa_issue WHERE volume_id = 1 AND NOT resolved GROUP BY 1, 2"
sqlite3 "file:$DB?mode=ro" "SELECT id, kind, created_at FROM event WHERE volume_id = 1 ORDER BY id DESC LIMIT 20"
```
`llm_call` has no job id: match it by volume and time, for a series queue by every volume of the series.

### Reproducing
- `--dry-run run` on a generated book goes through the pipeline without a model, but its answers are always well formed.
  `probe` with a model named after it calls that model even with `--dry-run`.
- For a model that misbehaves, write a test with `MockProvider` and the exact shape of the answer.
- For the app, `desktop/scripts/e2e_server.py` serves an invented library over the echo model; Playwright starts it.
- To try something on a real library, close everything that uses it and copy the **whole folder**; a `yomiflow.db`
  without its `-wal` file can miss the last writes. The copy is not fully separate: settings and keys are shared, and the
  books are still read from their first place while they exist there. Paid commands need the owner's consent and
  `--budget`.

## 7. Tests
`tests/AGENTS.md` has the rules and the shared builders. What tends to go wrong here, and so deserves a case: a second
run over the same data, a `human_locked` line in the way, Vietnamese combining marks (NFC), a book without chapters, a
setting that never reaches the use case, and Windows paths or encodings (CI runs there without UTF-8 mode).

A test cannot tell whether a translation got better. That is judged blind, on copies, with the owner's consent to the
cost: section 6 of `ARCHITECTURE.md`.

Three CI jobs that the checks in `CONTRIBUTING.md` leave out, for when you touch their area:
- **UI flows:** `pnpm --dir desktop/app e2e`, with Playwright's Chromium or `PW_CHROMIUM=/usr/bin/chromium`.
- **Input formats:** `uv run pytest -q -rs tests/content/formats/test_formats.py -k real_calibre`; without Calibre it
  skips.
- **The shell:** the steps of the `rust` job in `.github/workflows/tests.yml`, including the folders it creates first.
