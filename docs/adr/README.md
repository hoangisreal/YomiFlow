# Architecture decision records

Each record states one decision that is in force, why it was made, and what follows from it. Code comments and
rules point here (`ADR-0005`) instead of repeating the reasoning.

To change a decision, edit its record first (and the date in its status), then the code. Add a new record for a new
area; never renumber. Keep a record under about 350 words: the decision, why, and what follows. Details belong in the
code, older wording in `git log`.

| # | Decision |
|---|---|
| [0001](0001-epub-as-ir.md) | The original EPUB DOM is the intermediate representation |
| [0002](0002-input-formats.md) | Every input format becomes an EPUB before the pipeline |
| [0003](0003-series-bible.md) | Phase 1 builds a reviewed series bible (map → reduce) |
| [0004](0004-address-terms-by-relation.md) | Vietnamese address terms come from relation attributes and a rule table |
| [0005](0005-phase2-translation.md) | Phase 2 translates scene by scene in cached multi-turn sessions |
| [0006](0006-refine.md) | Refine is an optional diff-only edit that must not make QA worse |
| [0007](0007-qa-and-export.md) | QA only reports; hand edits are inviolable; exports are re-validated |
| [0008](0008-providers-and-routing.md) | First-party APIs by default, OpenAI-compatible profiles, model routes |
| [0009](0009-subscriptions.md) | Subscriptions only through the vendor's own, unmodified client |
| [0010](0010-secrets.md) | API keys live in the OS keyring or an encrypted vault, never in config |
| [0011](0011-local-api-and-sidecar.md) | One token-guarded local API (`/api/v1` + SSE) for the app and `serve` |
| [0012](0012-cli-for-agents.md) | The CLI is scriptable: stable exit codes and `--json` |
| [0013](0013-desktop-app.md) | Tauri 2 + React desktop app, one-button pipeline, "Paper & Ink" UI |
| [0014](0014-notebook-tools.md) | Notebook tools: replacement rules, term sets, style presets, model probe |
| [0015](0015-public-repository.md) | The public tree is built from an allow-list and scanned before release |
| [0016](0016-opds-on-the-home-network.md) | Exported books reach a reader over an opt-in, read-only OPDS listener on the LAN |
| [0017](0017-learn-from-a-reference-translation.md) | Learn names, terms, address and style from a Vietnamese translation the user adds |
| [0018](0018-japanese-source.md) | Japanese sources: per-volume source language, ja segmentation, prompts, QA, horizontal export |
| [0019](0019-translator-notes.md) | Translator's notes are opt-in per series and exported as EPUB footnotes |
| [0020](0020-blind-model-compare.md) | Two models on the sample chapter, judged blind, before choosing one |
| [0021](0021-series-queue-job.md) | A series queue job in the app, holding every volume of its series |
| [0022](0022-epub-custom-styling.md) | EPUB export styling and embedded Vietnamese fonts (TTF/OTF/WOFF2 + subsetting) |
| [0023](0023-autonomous-ai-review.md) | Autonomous AI review, targeted issue resolution, and quality audit |
| [0024](0024-layered-package.md) | The package tree is the layer diagram: imports only go down |
| [0025](0025-two-run-modes.md) | Two run modes: the readable pipeline and the automatic one-click run |
| [0026](0026-run-monitor-and-job-log.md) | Persisted job log and one shared run monitor |
| [0027](0027-errors-and-call-log.md) | Errors name the step, the model and the vendor's words; bad replies stay in the database |
| [0028](0028-arranging-the-library.md) | The reader arranges the library; the notebooks follow |
