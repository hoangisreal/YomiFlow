# YomiFlow architecture

What the project does, how data flows, where the code lives and how quality is measured. The reasons behind each
choice are in [`docs/adr/`](adr/README.md); commands and conventions are in `AGENTS.md`.

## 1. Product
- **Reader:** someone who reads English light novels and wants a Vietnamese translation that reads like a
  published book, not like machine "convert" text.
- **Input:** English EPUBs (retail or fan/Calibre builds) or Japanese originals (vertical retail EPUBs with ruby;
  ADR-0018); TXT, MOBI, AZW3, FB2 and DOCX are converted to EPUB first (ADR-0002).
- **Output:** a Vietnamese EPUB 3 that keeps the original shell — CSS, illustrations, TOC, valid fonts — for
  KOReader, Moon+ Reader, Foliate and Calibre (ADR-0001).
- **The hard part is address terms:** English has `I/you`; Vietnamese must choose `tôi/cậu`, `tớ/cậu`, `anh/em`,
  `em/chị`… by age, rank and closeness, and stay consistent across volumes. The bible, speech notes, negative QA and
  per-scene address pairs all exist for this (ADR-0003, ADR-0004).
- **Copyright:** real books live only in the gitignored data folder. Tests build synthetic EPUBs
  (`tests/support/epub_builder.py`) with invented names.

## 2. Terms
| Term | Meaning |
|---|---|
| series / volume / chapter / scene / part | series → volume → chapter (from the TOC) → scene (split at dinkus `* * *`) → part (scenes up to ~11k source tokens = one LLM conversation) |
| segment | one block of text (`<p>`, heading…) with a per-chapter `ordinal`, `source_hash` and skeleton `source_text` |
| skeleton / placeholder | the text the model sees: inline tags replaced by `<tN>…</tN>` (pairs) and `<tN/>` (atoms: br, img, noteref) |
| utterance | one quoted line inside a segment, id `n#k`; the model tags it `⟦n#k\|speaker>listener⟧` |
| bible | series-wide data: characters (2-letter code, gender, narration name), **address edges A→B**, glossary, POV |
| edge | A→B: `self_term` (how A refers to self) / `other_term` (how A addresses B) / `call_name`, anchored (volume, chapter, segment) when it changes mid-story; status `proposed`/`confirmed`/`pinned` |
| Phase 1 (prescan) | builds the bible: cast → per-chapter map → reduce (stronger model) → user review |
| Phase 2 (translate) | scene-by-scene translation in multi-turn sessions with a cached prefix |
| refine | diff-only editing pass: `session` (self-review in the cached session) or `editor` (separate stronger model) |
| human_locked | a segment the user edited by hand: no machine write may overwrite it |

## 3. Data flow
```
EN EPUB ──import──▶ formats/ (detect, TXT/Calibre → EPUB)  epub/ (zip/OPF/spine, span-soup cleanup by computed style)
                    segment/ (block → segment + skeleton, utterances, scenes, chapters; PIPELINE_VERSION)
                    store/ SQLite (series, volume, chapter, scene, segment, utterance)
        ──prescan─▶ prescan/phase1.py: cast list → per-chapter map (JSON facts) → reduce → bible/
                    bible/xungho.py: relation → pronoun pair from xungho.toml; user reviews in the app or CLI
        ──translate▶ translate/engine.py: each chapter split into parts; each part = one session:
                    [system tier 1][chapter tier 2]["Đã đọc."][scene 1 request][scene 1 answer]…
                    → parse.py (`[n] …` lines, notes) → placeholder validator → length check → repair
                    → store (human_locked guard); scene_turn keeps each turn as sent for replay
        ──qa──────▶ qa/checks.py: untranslated, placeholders, leftover English, length, quotes, utterance count,
                    pronouns forbidden by the active edge, echo, volume-level drift → issue inbox
        ──fix/refine▶ fix-pronouns (lines with address findings), refine (session|editor), review (autonomous
                    editor/resolve/audit, ADR-0023), redo selected lines
        ──export──▶ project.py: re-segment the original DOM, match (document, position, hash), polish,
                    apply translations, translator's notes as footnotes (opt-in, ADR-0019), translate the
                    TOC, drop fonts without Vietnamese glyphs, optional reading typography/fonts
                    (`epub/style.py`, ADR-0022), lang=vi, new uuid → VI EPUB, reopened and
                    validated; `--bilingual` (epub/bilingual.py) also keeps an English copy above each
                    translated body paragraph
```
`pipeline.py` chains read-ahead → translate → fix pronouns → refine → check as one job (ADR-0013).
A `compare` job translates the sample chapter with two models in a scratch copy of the database and shows
them as A/B, naming the models only after the reader picks (ADR-0020).

## 4. Code map (`src/yomiflow/`)
| Path | Role |
|---|---|
| `cli.py` | argparse front end; global `--data-dir --model --all-models --budget --concurrency --thinking --dry-run --json`; stable exit codes (ADR-0012) |
| `services.py` | use cases shared by the CLI and `/api/v1`; per-volume `flock` |
| `pipeline.py` | the one-button pipeline job; the blind two-model comparison job |
| `config.py` | `Settings`: model per step (`translate`, `prescan_map`, `prescan_reduce`, `fallback`), `[run]` limits, `app-settings.json` |
| `project.py` | import / reimport / export between EPUB and store; find-and-replace |
| `estimate.py` | cost/time estimate from measured token ratios |
| `formats/` | content sniffing, TXT → EPUB, Calibre conversion |
| `epub/` | read/write EPUB in place, computed style and span cleanup, Vietnamese glyph check, export typography & bundled fonts (`style.py`, `bundled_fonts/`, ADR-0022), covers, translator's-note footnotes (`footnotes.py`) |
| `segment/` | `structure.py` (segments, scenes, utterances, `PIPELINE_VERSION`), `placeholder.py` (skeleton, apply, validate) |
| `source_lang.py` | a volume's source language (`en`/`ja`): detection, Japanese script patterns (ADR-0018) |
| `store/` | SQLite, numbered migrations, `repo` (every query, pydantic models) |
| `bible/` | bible model and merge, pronoun lists, relation rules (`xungho.py` + `xungho.toml`), term usage, term sets, style presets |
| `prescan/phase1.py` | cast/map/reduce prompts (`p1-v*`, `red-v*`), map checkpoints, honorific cues |
| `translate/` | `prompt.py` (`p2-v*`, refine/review prompts), `engine.py` (`Translator`: translate, retranslate, fix, refine, redo, routes), `reviewer.py` (autonomous AI review/resolve/audit, ADR-0023), `parse.py` (answer parser, `polish`), `rules.py` (replacement rules), `suggest.py` (rule/term suggestions from repeated hand edits), `probe.py`, `dryrun.py` |
| `align/` | reference translation the user adds from disk (ADR-0017): `reader` (EPUB/TXT, Vietnamese check), `aligner` (chapter DP + Gale-Church paragraphs, pure), `store` (alignment JSON), `learn` (paid extraction of names/terms/address with evidence, style-example candidates) |
| `qa/checks.py` | `run_qa`, negative pronoun QA, `regressions` (refine guard) |
| `llm/` | request types, runtime (retry, budget, `llm_call` log), OpenAI-compatible, native Anthropic (`anthropic.py`), Batch API (`batch.py`) and Gemini clients, profiles + catalog, connections, keys, pricing, typed errors, ACP/`codex` subscription clients, Sign in with ChatGPT, mock |
| `secrets/` | keyring, encrypted vault, session store, backend choice (ADR-0010) |
| `web/` | `app.py` (`yomiflow serve` wrapper), `guards.py` (loopback Host/Origin CSRF guards), `api_v1.py` (`/api/v1` + SSE), `jobs.py` (one background job per volume; a series queue holds its series, ADR-0021), `opds.py` (opt-in read-only OPDS catalog of `out/` on the LAN, ADR-0016) |
| `sidecar.py` | desktop sidecar entry: token on stdin, `READY <port>` (ADR-0011) |

The desktop app lives in `desktop/`: `src-tauri/` (Rust shell), `app/` (React/TypeScript UI, generated API types),
`sidecar/` (PyInstaller build), `scripts/` (OpenAPI dump, smoke test, E2E servers, licences, release manifest).
Repo-wide maintainer tools (version bump, public snapshot, `pre-push` hook) live in the root `scripts/`.

## 5. Storage (SQLite `yomiflow.db`)
Tables: `series volume chapter scene segment utterance` (book structure) · `translation` (current text; `origin`
llm/cache/fallback/human/override; `human_locked`; speech `notes` plus the optional
translator's note `⟦n#tn|…⟧` (ADR-0019); `flag` stale/fallback; `raw_text` before
replacement rules) · `translation_attempt` (append-only history, including refused `valid=0` attempts) ·
`human_override` (hand edits by `source_hash` across volumes) · `translation_cache` · `scene_turn` (each scene's
request/answer for replay) · `bible` + `bible_snapshot` (JSON) · `prescan_result` (cast/map checkpoints) ·
`qa_issue` · `qa_rule_off` (`0007_qa_rule_off.sql`) · `replace_rule` · `batch_job` (`0009_batch_job.sql`) · `llm_call` (tokens, cache hit/miss, reasoning, USD, latency, error by `purpose`:
`prescan.map`, `translate.scene`, `translate.review`…) · `event` (refine checkpoints, `prescan.done`,
`bible.approved`, `source.lang` (a Japanese volume, ADR-0018), export, `compare.run`/`compare.pick`, `job.stop` (asked in another window), dismissed rule suggestions…) · `job`.

Data folder (`--data-dir`/`YOMIFLOW_DATA_DIR`; default `./data` if `./data/yomiflow.db` exists, otherwise the OS
folder via `platformdirs`: `~/.local/share/YomiFlow` · `%LOCALAPPDATA%\YomiFlow` ·
`~/Library/Application Support/YomiFlow`): `yomiflow.db`, `books/` (imported originals), `out/`, `locks/`,
`logs/`, `backups/`, `references/` (paragraph alignments of reference translations, with their Vietnamese paragraphs; the file itself is not kept). Config: `config.toml` in the user config folder (see `config.example.toml`).

## 6. Measuring quality
- Scores from different graders are not comparable. Compare two configurations with a **blind, order-swapped A/B**
  between two independent judges, keeping the answer key separate (`bench/blind_pack.py` builds the pack from two
  finished translations without new model calls).
- `bench/run_bench.py` compares model configurations on one chapter; output goes to the gitignored `bench/out/`.
  Only aggregate tables are copied into `docs/BENCHMARK.md`.
- Paid experiments always run on a copy of the data folder (`--data-dir <tmp copy>`) with `--budget`.

## 7. Tests and tooling
- `tests/` never touch the network: `MockProvider`/`EchoProvider`, fake subprocesses for CLI providers. Helpers:
  `tests/support/yf_helpers.py` (`fixture_volume`, `translator_responder`), `tests/support/epub_builder.py` (span
  soup, footnotes, ruby, fonts without Vietnamese glyphs). A segmentation fingerprint test forces a `PIPELINE_VERSION` bump.
- The OpenAPI snapshot test fails when `/api/v1` changes without regenerating `desktop/app/openapi.json` and the
  TypeScript client.
