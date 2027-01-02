# Rust-first: partial results

**Decision: keep v0.7.0.** This is an experiment, not a replacement candidate.
A is v0.7.0 (`a6d13fb`), B is Core v2 (`10c22d7`), C is the Rust parity
work in progress. D has not been measured. [Core CI at 0a8ce5e](https://github.com/hoangisreal/YomiFlow/actions/runs/53215055350)
tested Linux, Windows and macOS, not six installers or the native UI.

## Prescan (partial)

The offline differential includes 17 Phase 1 cases alongside 40 translation
and 41 alignment cases. It checks English and Japanese prompt digests,
chapter cuts and checkpoint keys, quote grounding, merged chapter facts,
address shifts, Japanese dialogue cues, and both reduce prompt variants.
Rust tests exercise the 8k/32k reasoning boundary, nested truncation,
and stopping at the first failed half. On the five frozen inputs,
the cast samples and 86 map parts (18 / 18 / 17 / 17 / 16) matched
the Python planner with an empty roster.

With an independent synthetic two-person cast, the Python runner and Rust
replay matched 96 full requests (20 / 20 / 19 / 19 / 18) and the JSON of
cast, map and reduce checkpoints on single-volume copies. The replay
interrupts after the first map part, consumes only remaining replies on
resume and reopens with no replies left. A Japanese test splits 32,006
characters into two parts, checks five checkpoints and leaves the volume
at imported. This is offline replay, not model quality evidence. The
prescan CLI, live JSON repair, earlier-volume inputs, address-rule resolution
and notebook merge are not integrated in Rust yet.

## Post-translation rules (partial)

Fresh and cached writes apply global rules before series rules, starting
from the unmodified machine output. The CLI test changes a self-matching
rule between a fresh write and a cache hit, checks the stored base text
and verifies that the locked line and scene history remain unchanged.
The Python differential covers entity escaping, a rejected placeholder
change, regex captures, disabled rules and editor replay after replacement.
The Rust regex grammar and legacy safety classifier are not Python parity:
known unsupported constructs (including lookaround and possessive repeats)
stop the translation before provider calls. No rule-management UI yet.

## Scene editing (partial)

The 40 translation cases also compare the editor system digest, version,
scene request, QA hint order, refusal reasons, unresolved questions and
merged annotations with A. The Rust guards cover the 12/40-character and
55%/75% boundaries. Tests include full-width annotation IDs and non-LF
line separators. On disposable copies after QA, A and C matched all 246
standalone editor requests (60 / 52 / 51 / 39 / 44) and all 243 session
requests (60 / 52 / 51 / 38 / 42), reviewed-text keys, statistics and scene
checkpoints. Reopening the store used zero more requests. This
is echo replay with an unchanged draft (`OK`), not a paid editing pass.

A separate generated replay checks accepted edits, missing tags, retained
annotations, doubts and locks against A, including event payloads, stats,
cache and original turns. The CLI fixture interrupts a two-batch scene
with a quota error: the first edit and doubt persist, but no whole-scene
checkpoint is published. A rejected edit leaves the draft intact and
returns exit 1. The CLI defaults to session review; `--mode editor` runs
standalone and `--mode both` refreshes QA between passes and targets
remaining editable findings. The fake ACP test exercises a doubt, its
correction and a restart without an extra request. Chapter selection,
force and scene policy are available. Native review requires matching-model
drafts in the selected chapters. This does not cover autonomous AI review.

## QA coverage

The native address checks cover role reversal, deliberate deviations, compounds,
quoted speech, context-sensitive pronouns and third-person references. The
corpus test compares 416 cases from the original tests and paired punctuation
variants against A. This is a per-utterance check, not an end-to-end QA count
or a precision/recall result on translated books.

`reference.py replay` now compares the QA inbox after each echo replay,
including message, severity, resolution and fingerprint in insertion order.
The five volumes matched A (1,921 / 1,740 / 1,555 / 1,544 / 1,448 findings,
8,208 total). Echo deliberately leaves source text; these numbers do **not**
measure translation quality. Generated CLI differentials cover English and
Japanese, dismissals, manual edits, anchor changes, deliberate deviations,
missing lines, glossary drift, repeated notes, and unresolved review events.
The synthetic live smoke output had zero findings on both implementations.

Separate Linux stress check: one synthetic chapter, every 1,000th line
missing, every other multiple of 100 containing two English stopwords,
remaining translations clean. Two consecutive QA runs each reported the
expected 100 findings on 10,000 lines and 1,000 on 100,000 lines, with no
duplicate open rows. No claim about throughput on real books.

## Reproducible comparison

Run from the experiment root after `uv sync --locked`:

```sh
cargo build --workspace --release --locked
cargo build --release --locked --example parity --example replay
uv run python bench/parity/reference.py inventory | diff - bench/reports/v0.7.0.json
uv run python bench/parity/reference.py cases | target/release/examples/parity | uv run python bench/parity/reference.py diff
YF_REPLAY_TEST=1 uv run pytest -o addopts="" -q tests/tooling/test_run_bench.py
```

The inventory contains 56 command entries and 141 HTTP operations, not a count of ports.
Rust CLI currently exposes list, backup, import, echo or AGY translate/refine, QA, export and
local reference add/status/remove. Reference learning, examples and provider
pricing are not ported; null price/quota is not a statement of free usage. Options,
errors and output are not yet fully compatible. No Rust HTTP server or Desktop switch yet.
Keep the original library untouched: use an isolated `--data-dir`. For release CLI
book operations set `YOMIFLOW_BOOK_PYTHON` to the absolute path of the virtualenv's
Python executable. Roll back by returning to A and its original data directory;
restore any test backup alongside the library, never on top of it.

The AGY text gateway requires confirmed Helium Low (combined or split model
and level), isolates the working directory, denies permission and executable
tool requests, and drops the lane on failure. Unlike A it does not grant even
in-folder file operations. The fixture covers prompt continuation, changed
history, late text and tools, cancellation, refusal and quota notices. An
unpriced subscription response is not a measurement of remaining quota.
The gateway adds no new runtime to bundle; process groups and Windows jobs
use libc and windows-sys already in the dependency graph (MIT/Apache-2.0).

The CLI requires explicit `--data-dir`, `--model agy:gemini-helium-low` and
`--budget` (finite USD 0–1) for this subscription path. Use `--dry-run` for echo.
Each call checks prior volume spend under lock. There is one AGY lane per
library; runs on independent benchmark copies must be scheduled serially.
On Linux the Python and Rust clients sent identical prompts and selected
identical sessions for three generated scenes including one repair. Translation,
cache, turn, notebook snapshot and status rows matched. Interruption, refusal
and quota tests used the same local fake with the book worker disabled.
Per-provider timeout settings, fallback routing for other providers, and full
subscription metering remain open. The CLI uses Tokio for signal handling
(MIT; signal dependencies MIT or Apache-2.0); Linux release size after this
step: 8,264,592 bytes, not an installer or a comparable startup measurement.

### Live AGY smoke, generated English EPUB only

The installed official `agy acp` sent a delayed high-effort notification
while selecting the model. The initial preflight rejected it **before** any
prompt (one zero-token attempt in the ledger). With setup notifications
handled, both prompts ran only after confirmation of Gemini Helium + low.
The isolated Rust CLI used a USD 1 cap and a nonexistent book worker during
translation. Two scenes / three lines were written, no fallback, no failures.
Both source and export passed EPUBCheck; translated italics survived. Resume
reused both turns with no additional calls.

| Scene | Latency ms | Input | Cache hit | Output |
|---|---:|---:|---:|---:|
| 1 | 88,916 | 19,431 | 0 | 110 |
| 2 | 79,641 | 19,675 | 17,384 | 73 |

The subscription reported 123 reasoning tokens in total; remaining quota
was unavailable. Zero API charges do not mean zero quota consumption. This
is not a benchmark, a review of translation quality or part of the pilot.

On a separate copy, `refine 1` with the same explicit route and budget
made two calls (5,372 and 3,172 ms; 29,895 input, zero cache hit, 279
output including 275 reasoning). Neither proposed an edit. A second run
reused both scenes without another call. The exported EPUB passed EPUBCheck
and native QA reported zero findings. Remaining subscription quota was
unknown; these two calls are separate from translation timings.

Another clean copy with `--mode both` sent two Helium Low session requests
(11,218 ms combined; 32,124 input, 13,959 cache hit, 239 output, 235
reasoning). There were no editable findings for the standalone pass.
Resume made zero additional calls. The exported EPUB passed EPUBCheck.
This tests routing and resumption, not literary quality or remaining quota.

For the private run, first use `reference.py freeze --folder LIBRARY --series ID`
(with optional `--books-dir BOOKS`) once. It requires a single verified snapshot
covering every scene **within each volume**. Keep all inputs and tapes under
ignored storage. Run `uv run python bench/parity/reference.py replay`. Each volume
starts from a new import and its own notebook, without translations or cache.
The reference uses echo, one worker, zero repair rounds. Rust consumes a copy of
the same input and must exhaust the recorded responses by full request digest.
Only aggregate counts are printed. This is not an AGY translation.

| Volume | Scenes | Segments | Requests |
|---:|---:|---:|---:|
| 1 | 60 | 2,368 | 60 |
| 2 | 52 | 2,257 | 52 |
| 3 | 51 | 1,937 | 51 |
| 4 | 38 | 2,010 | 40 |
| 5 | 42 | 1,947 | 44 |
| Total | 243 | 10,519 | 247 |

No differences in translation text (including pre-rule values), notes, cache keys,
origin, model or lock flags. The comparison also checks all cache entries, saved
scene requests/responses, notebook snapshots and volume status in both directions.
Separate synthetic tests exercise two repair rounds, speaker notes, continuation
lines, a Japanese short answer, locked edits and reuse of live or empty turns.
The Rust validator rejects text reduced to empty markup even when the original
outer tags can be reconstructed. This safety check is stricter than v0.7.0.
Separately, at 0a8ce5e, the five Rust CLI imports matched A on chapter, scene,
segment, document path/index and source hash. A second dry run wrote no new lines.
EPUBCheck exited 0 on all five inputs and all five exports. Echo rows are omitted
on export; this does **not** validate a fully translated EPUB.

## Startup microbenchmark (Linux, 0a8ce5e)

`bench/performance/measure.py ARMS.json --micro`, 30 rounds, rotating A/B/C.
Each arm invokes its own executable with `--data-dir {data} --json list`.
Cold means a new empty data directory, warm means a second process on the same
directory. No OS page-cache flush. Wall time includes process start and exit.
C release executable: 7,015,976 bytes, excluding Python worker and Desktop.

| Arm | State | Median ms | p95 ms | Std dev ms | Median CPU ms |
|---|---|---:|---:|---:|---:|
| A | cold | 651.57 | 1117.03 | 144.41 | 641.51 |
| A | warm | 628.96 | 700.91 | 80.29 | 627.27 |
| B | cold | 651.89 | 1088.98 | 132.90 | 642.11 |
| B | warm | 628.12 | 1055.95 | 118.86 | 626.80 |
| C | cold | 39.60 | 56.48 | 7.06 | 19.44 |
| C | warm | 2.49 | 3.72 | 0.51 | 2.35 |

Not Desktop readiness, sustained throughput or proof of the application targets.
No claim on RSS for short processes: sampling can miss peaks and the child can
inherit a high-water mark. Full engine, provider, QA, job, API, installer, fault
and quality gates remain open. No AGY quota used for the frozen series, no blind scores or live speed
estimates. The 30-scene pilot must precede the controlled and end-to-end runs.

## Blind scoring protocol (tested on generated fixtures only)

`bench/blind_pack.py series` takes five ordered volumes on each side. Use the
same seed for plain scoring and a separate `--evidence bench/out/frozen` pack.
The latter includes confirmed/pinned address terms scoped to excerpt lines;
it is not a substitute for independent review of identities and reveal times.
Each volume contributes ten disjoint 20-line passages per quarter, plus one
control per quarter. Keep the private key separate from the two sets of prompts.
Score using both presentation orders. With A as baseline and D in the B slot,
`b_minus_a_95` estimates D minus A per 1,000 source words. Each of 10,000
bootstrap replicates resamples 40 paired passages within each volume; quarters
are reporting groups, not additional bootstrap strata. The strict +0.5 upper
bound is applied before rounding. A numerical pass is not a quality verdict:
inspect control misses, invalid quotes and serious errors independently.
