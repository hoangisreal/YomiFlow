# `lib/library/` — the bookshelf's logic (screens: `pages/library/`)

## Rules
- Pure functions with a `*.test.ts` beside them, except the stores. The core checks and stores what these propose
  (ADR-0028); it never picks a number for a drop.
- While something is dragged nothing is measured and the page does not render: boxes are measured once, at the start,
  and `useDragView` renders only the books and shelves a new target concerns. Check with `PERF=1 … e2e library-perf`.

## Files
- `arrange.ts`: `dropAt`, `addTo` (the numbers a drop gives), `placed` (the shelf shown before the answer),
  `consequences` (what to ask about first)
- `geometry.ts`: `gapAt`, `edgeSpeed` · `shelves.ts`: `shelvesOf` (order), `span`, `nameAlone`, `sharedName`
- `dragView.ts`: `showDrag`, `useDragView`, `bookLook` (a store: what is shown while dragging)
- `importQueue.ts`: `importQueue` (reads, waits, imports one at a time), `doubts` · `imports.ts`: `useImports`
- `dropped.ts`: `filesOf` (dropped files and folders), `shellFiles` (the same on Linux), `booksOf`, `ACCEPT`
- `view.ts`: `useLibraryView`, `toggleFolded` (a store in localStorage: order, layout, folded shelves)
