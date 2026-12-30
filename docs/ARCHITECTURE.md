# YomiFlow architecture

Product, vocabulary, data flow, the code map and how quality is measured. "To change X, open Y" is in
[`CONTRIBUTING.md`](../CONTRIBUTING.md); the files of each folder are in its `AGENTS.md` (table in the root one);
database tables are in `src/yomiflow/infra/store/AGENTS.md`; why each choice was made is in
[`docs/adr/`](adr/README.md).

## 1. Product
- **Reader:** someone who reads light novels and wants a Vietnamese translation that reads like a published book, not
  like machine "convert" text.
- **Input:** English EPUBs (retail or fan/Calibre builds) or Japanese originals (vertical retail EPUBs with ruby,
  ADR-0018). TXT is converted to EPUB in Python; MOBI, AZW3, FB2, DOCX, ODT and RTF through Calibre
  (ADR-0002).
- **Output:** a Vietnamese EPUB that keeps the original shell — CSS, illustrations, TOC, valid fonts — for
  KOReader, Moon+ Reader, Foliate and Calibre (ADR-0001). It has the EPUB version of the source: a book in EPUB 2
  stays EPUB 2.
- **The hard part is address terms:** English has `I/you`; Vietnamese must choose `tôi/cậu`, `tớ/cậu`, `anh/em`,
  `em/chị`… by age, rank and closeness, and stay consistent across volumes. The bible, speech notes, negative QA and
  per-scene address pairs all exist for this (ADR-0003, ADR-0004).

## 2. Terms
| Term | Meaning |
|---|---|
| series / volume / chapter / scene / part | series → volume → chapter (from the TOC) → scene (split at dinkus `* * *`) → part (scenes up to ~11k source tokens = one LLM conversation) |
| segment | one block of text (`<p>`, heading…) with a per-chapter `ordinal`, `source_hash` and skeleton `source_text` |
| skeleton / placeholder | the text the model sees: inline tags replaced by `<tN>…</tN>` (pairs) and `<tN/>` (atoms: br, img, noteref) |
| utterance | one quoted line inside a segment, id `n#k`; the model tags it `⟦n#k\|speaker>listener⟧` |
| translator's note | optional footnote of a line, `⟦n#tn\|…⟧`, kept beside the speech notes (ADR-0019) |
| bible ("Sổ tay" in the app) | series-wide data: characters (2-letter code, gender, narration name), **address edges A→B**, glossary, POV |
| edge | A→B: `self_term` (how A refers to self) / `other_term` (how A addresses B) / `call_name`, anchored (volume, chapter, segment) when it changes mid-story; status `proposed`/`confirmed`/`pinned` |
| Phase 1 (prescan, "read ahead") | builds the bible: cast → per-chapter map → reduce (stronger model) → user review |
| Phase 2 (translate) | scene-by-scene translation in multi-turn sessions with a cached prefix |
| refine | diff-only editing pass: `session` (self-review in the cached session), `editor` (separate stronger model) or `both` (`editor` only where a finding is left) |
| AI review | bounded auto-resolve of QA findings, consistency check, then a scored sample or a read of every line (ADR-0023) |
| route | the translate model plus the ordered models a job may switch to (ADR-0008) |
| human_locked | a segment the user edited by hand: no machine write may overwrite it |

## 3. Data flow
```
EPUB ──import────▶ formats/ (detect, TXT/Calibre → EPUB) → epub/ (span-soup cleanup by computed style) →
                   segment/ (blocks → segments + skeletons, utterances, scenes, chapters) → store/ (SQLite)
     ──prescan───▶ prescan/: cast list → per-chapter map (JSON facts) → reduce → bible/ (relation → pronoun pair by
                   rule table) → the user reviews in the app or CLI
     ──translate─▶ translate/: chapters in parallel, each split into parts; one part = one session:
                   [system tier 1][chapter tier 2]["Đã đọc."][scene 1 request][scene 1 answer]…
                   → parse → placeholder and length checks → repair → replacement rules → store (human_locked guard);
                   scene_turn keeps each turn as sent, for replay
     ──qa────────▶ qa/: per-line and volume-level findings → issue inbox
     ──fix───────▶ fix-pronouns (lines with address findings) · refine · AI review · redo selected lines
     ──export────▶ library/: re-segment the original DOM, match (document, index, hash), apply translations, notes,
                   TOC, fonts, typography, language and identity → VI EPUB, reopened and validated
```
The app's one button (`pipeline.py`) chains read ahead → translate → fix pronouns → refine → check as one job
(ADR-0013). Two modes share those steps: the pipeline stops for notebook review and follows the AI-review setting;
the automatic mode (`run_auto`, ADR-0025) approves the notebook, runs AI review and one bounded redo pass, exports the
EPUB and leaves the remaining findings to the reader. Neither stops for a few lines no model could translate.
A series queue runs Phase 1 and Phase 2 volume by volume and stops at a notebook to review (ADR-0021); its automatic mode runs the full automatic pipeline per volume. A `compare` job
translates the sample chapter with two to six models in a scratch copy of the database and names them only after the reader
picks (ADR-0020). A reference translation the user owns can teach the bible (ADR-0017).

## 4. Processes
The CLI runs everything in-process. The desktop app is a Tauri shell that starts the Python sidecar and
talks to its `/api/v1` over loopback with a token (ADR-0011). Both may use one library at the same time: a file lock
per volume keeps two jobs off the same book, and one per running job shows whether its process is still alive.

## 5. Files on disk
- Data folder: `--data-dir`, else `YOMIFLOW_DATA_DIR`, else `./data` if it holds a `yomiflow.db`, else the OS folder
  (`~/.local/share/YomiFlow` · `%LOCALAPPDATA%\YomiFlow` · `~/Library/Application Support/YomiFlow`). It holds
  `yomiflow.db`, `books/` (imported originals), `out/` (exports), `fonts/` (uploaded), `references/` (alignments with
  a reference translation, not the file itself), `termsets/`, `style_presets/`, `locks/`, `logs/`, `backups/`.
- Config folder: `~/.config/yomiflow` on Linux, the OS config folder elsewhere: `config.toml` (format:
  `config.example.toml`), `app-settings.json` (written by the app), `xungho.toml` (the user's address rules),
  `secrets/`. `YOMIFLOW_CONFIG` names another `config.toml`; `app-settings.json` is then read beside that one.

## 6. Measuring quality
- Scores from different graders are not comparable. Compare two configurations with a **blind, order-swapped A/B**
  between two independent judges, never the author of the change, keeping the answer key apart
  (`bench/blind_pack.py` builds the pack from two finished translations without new model calls). Judges only list
  errors; the script counts the points. `bench/consistency.py` shows lost context. How both count: `bench/README.md`.
- `bench/run_bench.py` compares model configurations on one chapter.

## 7. Code map
Folders of `src/yomiflow/`, top to bottom. A layer uses itself and the ones below, never one above (ADR-0024).
```
desktop/src-tauri (shell) ── starts ──▶ interfaces/sidecar.py
desktop/app (React) ── HTTP + SSE ──▶ interfaces/web/
interfaces/   cli/ · web/ · sidecar.py          input and output only, no logic of their own
usecases/     services/ · library/ · pipeline.py · planning.py · config.py · estimate.py
engines/      translate/ ▶ qa/ · align/ ▶ prescan/ · lines.py
content/      formats/ ▶ epub/ ◀ segment/ · bible/
infra/        store/ · llm/ ▶ secrets/ · system/
shared/       errors.py · source_lang.py · paths.py
```
