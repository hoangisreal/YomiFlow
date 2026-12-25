# ADR-0028: The reader arranges the library; the notebooks follow

**Status:** accepted (2026-12-25)

## Context
A volume got its series and number at import and kept them. A wrong guess ("Heroines" beside "Heroines!") split a
series in two, each with its own notebook. The number is not a label: narrators and address terms are anchored to it.

## Decision
- One use case, `arrange_volumes`, moves, renumbers and retitles volumes: all of them or none. Its answer holds the
  places before, and sending them back is the undo.
- **Translations and hand edits stay with the volume.** From then on it is translated with the notebook of the series
  it is in, so Phase 1 is asked for again (`prescan.restart`). The chapter checkpoints stay, and only the merge into the
  notebook is paid.
- **A new number is followed in the notebook** (`remap_volumes`).
- **The notebook a volume leaves is not touched**, so moving it back restores Phase 1 and the approval for free. Once
  its old number goes to another volume, narrators anchored to it are dropped and its terms belong to no volume.
  `series.place` events record who left and which numbers were taken.
- A series that moves in as a whole brings its notebook when the target has none.
- Hand edits are remembered in the new series as well; an edit that series already has wins.
- Nothing moves while a volume of either series is at work: a run reads its number and notebook once, at the start.
- An emptied series keeps its row and notebook, and gives up its name when another series wants it.
- `series.position` is the order the reader gave the shelf. How the shelf is sorted and shown is a setting of the app.

## Consequences
- A changed notebook changes its digest: the next run of a half-translated volume misses the cache once.
- Files already exported keep their old name and number until the next export. An export overwritten by another
  volume's is no longer offered.
- Rules and switched-off checks belong to the series and do not move with a volume.
