# `pages/` — one file per screen (rules: `desktop/app/AGENTS.md`)

## Files
- `Library.tsx`: bookshelf, import: `Library`, `Shelf`, `QueueButton`, `ImportSheet`
- `Volume.tsx`: `Volume` picks the panel by state (`Start`, `Running`, `Finished`); `LastJob`, `Stepper`,
  `IssueRow`, `EstimatePanel`, `ExportActions`, `Contents`
- `Editor.tsx`: `Editor`, `Reader` (read mode), `SegmentRow` (side by side), `TranslatorNote`, `Layers` (versions)
- `Bible.tsx`: series notebook and address review: `Bible`, `CharacterCard`, `AddressLine`, `StyleNotes`, `Termsets`
- `Inbox.tsx`: `Inbox` (open issues by kind)
- `Tools.tsx`: `Tools`, `FindReplace`, `Rules`, `Suggestions`
- `Compare.tsx`: `Compare` (blind A/B of two models, ADR-0020)
- `Settings.tsx`: `Settings`, `Updates`, `BudgetCard`, `SecretStore`, `ReviewDefaults`
- `settings/Connections.tsx`: `Connections`, `ConnectionRow`, `ProviderForm`, `ChatGptSignIn`
- `settings/StageModels.tsx`: `StageModels`, `ModelPicker` (model per pipeline step)
- `settings/Share.tsx`: `Share` (OPDS on the home network, off by default)
- `settings/useConnections.ts`: `useConnections`, `useModelList`, `useKeyChanged`

`pages.test.tsx` renders whole pages over a faked sidecar: its fixtures need every new required API field.
