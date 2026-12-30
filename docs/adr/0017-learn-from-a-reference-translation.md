# ADR-0017: Learn from a reference translation the user already has

**Status:** accepted (2026-12-18, amended 2026-12-29)

## Context
Many readers own a Vietnamese translation of earlier volumes. It settles what the notebook asks for: names, terms, how
pairs address each other, the voice. The translation is someone else's work, so YomiFlow only reads a file the user
picks from disk: no URL, no download, no site-specific code, and tests use an invented book.

## Decision
- **`align/`** reads an EPUB or TXT and refuses one that is not Vietnamese. It pairs chapters (monotone DP over length,
  numbers and shared names) and paragraphs (Gale-Church with anchors) in plain Python, with a confidence per pair.
- **The wrong book is refused:** under 45% of paragraphs paired at ≥ 0.5 (the right book scores about 0.9, a wrong one
  0.2–0.3).
- The alignment is a JSON file, `data/references/volume-<id>.json`; the user's file is not kept. After a re-import it
  is stale until the file is added again.
- **Learning is a paid job** (`reference-learn`) on the `prescan_map` route. Confident pairs go in batches of 30k
  characters, up to 240k. Only names, terms and address words really found in that batch's Vietnamese are kept.
  A batch's answer is stored until every batch has been heard, so a run that stopped or failed asks only for the rest
  (added 2026-12-29); removing the translation removes those answers too.
- **Results are proposals.** Confirmed, pinned and user-set entries stay, and disagreements are listed. Reruns of
  Phase 1 keep reference words like a user's choice. Any change asks for a fresh approval of the bible.
- **Style examples:** up to 5 pairs of 30–120 words, picked automatically or by the user, stored in the bible. They add
  a section to the translate prompt; without them the prompt is byte-identical to before.
- The app says that learning, and every translate request with examples, sends excerpts to the provider.

## Not adopted
Fetching from a site; keeping the uploaded file; an embedding model (a new dependency, and alignment works without);
learning for a volume other than the one it is added to; examples in the refine prompt, until measured.
