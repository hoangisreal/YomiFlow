# ADR-0017: Learn from a reference translation the user already has

**Status:** proposed (2026-12-18)

## Context
Many readers already own a Vietnamese translation of earlier volumes (or of this one). It settles exactly what the
notebook asks for: how names are written, which terms the fandom knows, how each pair of characters addresses each
other, and the voice of the series. Typing that in by hand is slow, and Phase 1 guesses it from English alone.

Two limits are fixed. The translation is someone else's work, so YomiFlow only reads a file the user picks from their
own disk: no URLs, downloading, scraping or site-specific code, and the repository holds no real translation (tests
generate an invented book in both languages). Learning sends excerpts to the model provider, and style examples go
out with every translate request, so the app says both where the user adds the file.

## Decision
- **New package `align/`.** `reader` opens EPUB (TXT through the existing `ensure_epub`; no Calibre formats), cleans
  and segments it like an import, and refuses a file that is not Vietnamese (share of words with Vietnamese marks),
  empty, too large (256 MB) or another format, with coded errors. `aligner` is pure, deterministic Python:
  chapters by a monotone DP over reading order (length ratio, chapter numbers, shared name/number anchors, a skip cost
  for a translator's page or a missing chapter); paragraphs by Gale-Church (1-1, 1-2, 2-1, 1-0, 0-1) with the
  volume's own length ratio and an anchor bonus. Each bead gets a confidence in [0, 1].
- **Stored as a JSON file, not a table:** `data/references/volume-<id>.json` with segment ids, the Vietnamese
  paragraphs of matched chapters and per-pair scores. No migration. The uploaded file is not kept. A reimport makes a
  new volume (new segment ids), so the file moves to the new volume and reads as stale until the file is added
  again: learning and examples refuse it, and no copy is left behind under the old id.
- **Wrong book is refused:** under 45% of English paragraphs paired with confidence ≥ 0.5 means another volume
  (synthetic: right book ~0.9, wrong ~0.2-0.3); nothing is saved.
- **Learning is a paid job** (`reference-learn`, CLI `reference <vid> learn`) reusing Phase 1's machinery: the
  `prescan_map` route, `volume_lock`, `volume_budget`, `ask_json`, retries and off-peak gate. Confident pairs (dialogue
  and names first, capped at ~240k characters) go in ~30k-character batches; the model returns names, terms and
  address pairs with a quoted line. Only what the Vietnamese of that batch really contains is kept (names/terms must
  appear; address evidence must be a quote that contains the words), then votes are tallied across batches.
- **Merged as proposals, never over the user:** new entries are `proposed` with `origin: "reference"` and up to three
  quotes as evidence; confirmed or pinned entries and user-set address pairs are kept and the disagreement is listed
  (address: an edge proposal). Phase 1 reruns keep reference words (merge rules treat `terms_from: "reference"` and
  `origin: "reference"` like the user's choice for wording). Words for a later volume that differ from an earlier
  volume's unreviewed edge start a new anchor rather than rewrite it. A learn run that adds, changes or proposes
  anything records a `bible.review_needed` event: `repo.bible_approved` (used by the queue, the pipeline and the
  app) then wants a fresh approval, as after Phase 1. A dry run (echo model) changes nothing.
- **Style examples:** up to 5 pairs (30-120 words, high confidence, with dialogue) auto-picked one per chapter or
  chosen by the user, stored in the bible (`style_examples`, so exporting a notebook carries them). The translate
  system prompt appends a "Văn mẫu" section only when there are examples: `EXAMPLES_PROMPT_VERSION` is `p2-v7-ex`, and the prompt
  is byte-identical to v5 without examples (the bible JSON has no new key either). Refine's prompt is unchanged.
- **Surfaces:** `/api/v1/volumes/{vid}/reference` (POST multipart upload, GET, DELETE), `.../reference/examples`
  (GET, PUT with the bible revision), job kind `reference-learn`; CLI `yomiflow reference <vid> [add PATH | learn |
  examples [--auto|--set ID...|--clear] | remove]`, where only `learn` is paid; a panel on the notebook page.

## Not adopted
Fetching a translation from a site or URL; keeping the uploaded file; an embedding model for alignment (a new
dependency, and Gale-Church plus anchors is enough for a translation of the same book); learning from a translation of
a different volume than the one it is added to; examples in the refine prompt (revisit with measurements).
