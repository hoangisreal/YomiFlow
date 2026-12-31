# ADR-0028: The reader arranges the library; the notebooks follow

**Status:** accepted (2026-12-25, amended 2026-12-31)

## Context
A volume got its series and number at import and kept them. A wrong guess ("Lantern Days" beside "Lantern Days!") split a
series in two, each with its own notebook. The number is not a label: narrators and address terms are anchored to it.

## Decision
- One use case, `arrange_volumes`, moves, renumbers and retitles volumes: all of them or none. Its answer holds the
  places before, and sending them back is the undo.
- **Translations and hand edits stay with the volume.** From then on it is translated with the notebook of the series
  it is in, so Phase 1 is asked for again (`prescan.restart`). The chapter checkpoints stay, and only the merge into the
  notebook is paid.
- **A new number is followed in the notebook** (`remap_volumes`).
- **The notebook a volume leaves is not touched**, so moving it back restores Phase 1 and the approval for free. Once
  its old number goes to another volume, narrators anchored to it are dropped and its terms belong to no volume; an
  import or a restored volume takes a number in the same way. Of two pairs that then start at one place one
  stays, what a person settled before a guess; the words of another that was settled too are kept
  among the notebook's `proposals`, which `yomiflow bible` prints. `series.place` events record who left
  and which numbers were taken.
- **Undo restores the notebook itself.** What was released has no volume to follow back, so `series.renumbered` events
  point to a snapshot from before. It is used only when the numbers return exactly and nobody changed the notebook
  since; otherwise the entries follow the numbers. A removed volume has no part in it: once its number was taken, it
  is read ahead again when restored, also when that was undone.
- A series that moves in as a whole brings its notebook when the target has none, settings included. That copy goes
  when every volume it came with has left, unless somebody worked on it.
- Hand edits are remembered in the new series as well; an edit that series already has wins.
- Nothing moves while a volume of either series is at work: a run reads its number and notebook once, at the start.
- An emptied series keeps its row and notebook, and gives up its name when another series wants it.
- **A book waits before it is imported.** `POST /imports` keeps the file in `<data>/staging` and answers with a guess:
  title, series (compared with the shelf without case, marks and punctuation), number, and whether this very file is on
  the shelf. The reader corrects it; only the commit writes to the library. Books left waiting for 24 hours are removed
  when the app starts.
- `series.position` is the order the reader gave the shelf. How the shelf is sorted and shown is a setting of the app.

## Consequences
- A changed notebook changes its digest: the next run of a half-translated volume misses the cache once.
- Files already exported keep their old name and number until the next export. An export overwritten by another
  volume's is no longer offered.
- Series whose names differ only in signs a file name cannot carry export to different files: the later one gets a mark
  after its name. A book exported before the other series took the name keeps its file.
- The export log says whose file it is, by its path. A file the log does not know is not written over: the export gets
  a number. Only a file the reader names with `-o` is.
- Rules and switched-off checks belong to the series and do not move with a volume.
