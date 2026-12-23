# `components/` — shared UI (rules: `desktop/app/AGENTS.md`)

## Files
- `ui.tsx`: `Button`, `Panel`, `Badge`, `ErrorBox`, `Segmented`, `Page`, `INPUT`, `SELECT`
- `icons.tsx`: the hand-drawn line icons (no icon package)
- `Shell.tsx`: `Shell` (sidebar and navigation) · `JobTray.tsx`: `JobTray` (running job cards)
- `JobsProvider.tsx`: `JobsProvider`, the one SSE stream; screens read it through `lib/jobs/jobs.ts`
- `ConfirmProvider.tsx`: `ConfirmProvider`, the in-page confirm dialog · `PageError.tsx`: `PageError`
- `QuickSearch.tsx`: `QuickSearch` (Ctrl/⌘+K) · `SearchSelect.tsx`: `SearchSelect`
- `BookCover.tsx`: `BookCover` · `VolumeCrumb.tsx`: `VolumeCrumb` (header of a volume's sub-pages)
- `IssueTools.tsx`: `QaRules`, `KeepForm` · `CoverageNotice.tsx`: `CoverageNotice` (unread chapter files)
- `ExportStylePanel.tsx`: `ExportStylePanel` (fonts and typography, ADR-0022)
- `ReviewReportCard.tsx`: `ReviewReportCard` (AI review, ADR-0023)
- `ReferencePanel.tsx`: `ReferencePanel` (learn from a translation, ADR-0017)
- `NotConnected.tsx`: `NotConnected` (no AI connected for a needed step)
- `ProviderIcon.tsx`: `ProviderIcon`
