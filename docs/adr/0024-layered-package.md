# ADR-0024: The package tree is the layer diagram

**Status:** accepted (2026-12-23)

## Context
The core had grown to 14 packages and 11 loose modules side by side in `src/yomiflow/`. Which one may use which
was written in a document only, and five pairs had come to import each other. Eight modules were 1,000 to 2,400
lines long, so finding where a change belongs meant searching inside files.

## Decision
Six layers, each a folder of `src/yomiflow/`. A module imports its own layer and the layers below, never above:

| Layer | Holds |
|---|---|
| `interfaces/` | front ends: `cli/`, `web/`, `sidecar.py`. They parse input and show results, no rules of their own |
| `usecases/` | what the app does for a user: `services/`, `pipeline.py`, import and export, settings, estimates |
| `engines/` | work on a book: `prescan/`, `translate/`, `qa/`, `align/`, and `lines.py`, the stored line they share |
| `content/` | books and the notebook: `epub/`, `segment/`, `formats/`, `bible/` |
| `infra/` | the outside world: `store/`, `llm/`, `secrets/`, `system/` |
| `shared/` | helpers with no dependency on the rest: `errors.py`, `source_lang.py`, `paths.py` |

- Two packages never import each other, not even in the same layer or inside a function.
- What a lower layer needs from a higher one is passed in: `make_provider` is given the echo reply function.
- A module has at most 900 lines. The eight that were longer are listed in the test until they are split; the list only
  gets shorter.

`tests/contract/test_layers.py` checks all of it.

## Consequences
- The engines read and write through `infra/store/` directly. There is no repository interface to implement: the app
  has one database, and a second set of types would only be copied back and forth.
- Python module paths are not a public interface (`CONTRIBUTING.md`), so nothing is kept at the old ones.
- `git log --follow` crosses the move, which changed imports only.
