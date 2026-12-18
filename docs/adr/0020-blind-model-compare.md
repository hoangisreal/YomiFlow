# ADR-0020: Compare two models on the sample chapter, judged blind

**Status:** proposed (2026-12-18)

## Context
New readers pick a translate model by price or hearsay. The app already translates a sample chapter
(`sample` job, `services.sample_chapter`) and the project judges quality blind (`bench/blind_pack.py`,
ARCHITECTURE §6), but a reader had no way to see two models on their own book side by side without the names
nudging the verdict. Translating the sample twice in the volume itself would overwrite the first model's lines
(and any hand edits), and the second run would resume from the first instead of starting fresh.

## Decision
- **Job `compare`** (`POST /api/v1/volumes/{vid}/compare` with `route_a`, `route_b`, optional `budget_usd`):
  `pipeline.compare` reads ahead when the notebook is new (both models need it; it is kept for the real run), then
  `services.compare_models` translates the sample chapter once per model. Two identical, free (`:free`) or
  malformed models are refused (422) before anything is paid; a model without a key or a running app is refused
  like any job (409).
- **Scratch copy, not the volume.** Each side runs the normal Phase 2 engine (same prompt and segmentation, no
  version bumps) against a copy of the database made with the SQLite backup API in a temporary folder of the data
  directory, with the sample chapter reset to untranslated there (`repo.reset_chapter_in_copy`, which refuses any
  file not named `*.scratch.db`). So both sides start from the same state, hand edits are neither shown as a
  model's answer nor touched, and the volume's `translation`, `scene_turn` and cache stay as they were. The copy
  is deleted afterwards. Each side is one model alone: no chain and no refusal fallback, which would put a third
  model's lines into a side.
- **Money:** both sides share one `Budget` from `volume_budget` (the volume cap holds; `budget_usd` lowers it for
  this run), run under `volume_lock`, and record their calls against the volume with the purpose prefix
  `compare.` (a "compare" line in the step costs). The cost question quotes reading ahead (when needed) plus the
  chapter priced for each model, beside one trial chapter with the volume's own model: "about twice a trial".
- **Blind by construction.** The server draws which model is A, and separately the order the two run in, so
  neither the progress line ("Lượt 1/2", never A/B) nor the live cost tells the sides apart. `GET .../compare`
  returns the lines as A/B, the two models sorted by name, and only the total cost until a pick exists.
- **Storage in `event` rows, no migration.** A finished run is one `compare.run` event (chapter, the A/B mapping
  with each side's cost and failed lines, and the two texts per segment); the pick is a `compare.pick` event
  pointing back to it (`ref`), carrying the verdict and the revealed models and costs. The first pick stands. A
  comparison is a one-off record read whole, which is what `event` already holds; a table would add a migration
  for no query the app needs. The series' latest pick (any volume) is returned with the state, so the app (or a
  later feature) can suggest that model for the series.
- There is no per-series model setting, so the app shows the winner and points to Settings instead of a "use for
  this series" button.

## Consequences
- A comparison temporarily needs disk space for one copy of the database. A copy left behind by an app
  closed mid-run (its cleanup never ran) is deleted by the next comparison once it is two days old.
- The pick says which model the reader preferred on one chapter, nothing more; it changes no setting.
- Lines a model could not translate show as missing on its side; a cancelled or over-budget comparison stores
  nothing (what it spent is still counted on the volume).
