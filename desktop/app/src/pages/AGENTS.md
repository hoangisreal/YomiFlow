# `pages/` — one screen each; the big ones have a folder (rules: `desktop/app/AGENTS.md`)

## Files
Bookshelf and import
- `library/Library.tsx`: `Library` (selection, menus) · `library/Shelf.tsx`: `Shelf`, `Books`, `ShelfBook`
- `library/useShelfDrag.ts`: `useShelfDrag` (what is dragged where) · `library/useArrange.ts`: `useArrange` (asks,
  saves, undoes every change of the shelf)
- `library/Dialogs.tsx`: `Dialogs` (edit, move, merge, rename) · `library/Bars.tsx`: `ViewBar`, `SelectionBar`,
  `NoticeBar` · `library/Empty.tsx`: `EmptyLibrary` (the first run) · `library/Removed.tsx`: `Removed`
- `library/useWindowDrop.ts`: `useWindowDrop` (files from outside; the import itself: `components/ImportSheet.tsx`)
- `library/QueueButton.tsx`: `QueueButton`, `QueueNote`

Volume: `Volume` picks the panel by state (`Start`, `Running`, `Finished`)
- `volume/Volume.tsx`: `Volume`, `CoverColumn` · `volume/plan.ts`: `STEP_KEYS`, `planWords`, `money`
- `volume/Stepper.tsx`: `Stepper` · `volume/NextStepPanel.tsx`: `NextStepPanel`, `MoreActions`
- `volume/Start.tsx`: `Start` · `volume/Running.tsx`: `Running` · `volume/Finished.tsx`: `Finished`
- `volume/LastRun.tsx`: `LastRun`, `LastJob` · `volume/StepActions.tsx`: `StepActions` · `volume/StartOver.tsx`: `StartOver`
- `volume/IssueRow.tsx`: `IssueRow` · `volume/EstimatePanel.tsx`: `EstimatePanel` · `volume/Contents.tsx`: `Contents`
- `volume/ExportActions.tsx`: `ExportActions`, `Illustrations`, `ExportReportView`

Editor
- `editor/Editor.tsx`: `Editor` · `editor/Reader.tsx`: `Reader` (read mode), `Paragraph`
- `editor/SegmentRow.tsx`: `SegmentRow` (side by side), `RedoLine`, `FarCells` (its text only, while out of view) ·
  `editor/useNearView.ts`: `useNearView` · `editor/TranslatorNote.tsx`: `TranslatorNote`
- `editor/Layers.tsx`: `Layers` (versions) · `editor/drafts.ts`: `useDrafts`, `useLeaveGuard` (unsaved edits)
- `editor/EditorBar.tsx`: `EditorBar`, `BookSearch`, `ModeSwitch` · `editor/ChapterPager.tsx`: `ChapterPager`
- `editor/nextIssue.ts`: `findNextIssueChapter`, `useNextIssue` · `editor/TypoPanel.tsx`: `TypoPanel` · `editor/typo.ts`: `loadTypo`
- `editor/style.ts`: `EDIT_BOX`

Series notebook and address review
- `bible/Bible.tsx`: `Bible` (tabs) · `bible/People.tsx`: `People`, `Identity` · `bible/Pairs.tsx`: `Pairs`, `PairRow`
- `bible/Terms.tsx`: `Terms` · `bible/Style.tsx`: `Style`, `Examples`, `ExampleForm` · `bible/Termsets.tsx`: `Termsets` · `bible/ShareNotebook.tsx`: `ShareNotebook`
- `bible/AskAi.tsx`: `AskAi` (a model proposes) · `bible/EntryPicker.tsx`: `EntryPicker` (entries to tick, for both)
- `bible/useNotebook.ts`: `useNotebook` (every save, with its revision; undo)
- `bible/editing.ts`: `useEditing`, `useEntryForm` · `bible/entries.tsx`: `EntryFormBox`, `Field`, `ListBar`

Settings
- `settings/Settings.tsx`: `Settings` (tabs), `Folders` · `settings/Updates.tsx`: `Updates`
- `settings/BudgetCard.tsx`: `BudgetCard` · `settings/SecretStore.tsx`: `SecretStore`
- `settings/ReviewDefaults.tsx`: `ReviewDefaults` · `settings/Probe.tsx`: `Probe`
- `settings/Connections.tsx`: `Connections`, `ConnectionRow`, `ProviderForm`
- `settings/StageModels.tsx`: `StageModels`, `ModelPicker` (model per pipeline step)
- `settings/Share.tsx`: `Share` (OPDS on the home network, off by default)
- `settings/useConnections.ts`: `useConnections`, `useModelList`, `useKeyChanged`

Screens in one file
- `Monitor.tsx`: `Monitor` (all active jobs, series queues, history of finished jobs)
- `Inbox.tsx`: `Inbox` (open issues by kind) · `Tools.tsx`: `Tools`, `FindReplace`, `Rules`, `Suggestions`
- `Compare.tsx`: `Compare` (blind, two to six models, ADR-0020)

`pages.test.tsx` renders whole pages over a faked sidecar: its fixtures need every new required API field.
