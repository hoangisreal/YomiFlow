# `desktop/app/src/` — shared UI, hooks and pure logic

The screens have their own guide, `pages/`; the bookshelf's logic too, `lib/library/`.

## Files
App
- `router.tsx`: `router` (all routes) · `main.tsx`: boot · `i18n.ts`: `setLang`, `LANGS`
- `api/client.ts`: `api`, `unwrap`, `unwrapVoid`, `upload`, `ApiError`, `Schemas` (`api/schema.d.ts` is generated)
- `locales/vi.ts` (the shape every language matches), `locales/en.ts`
- `index.css`, `fonts.css`: design tokens and bundled fonts · `test/setup.ts`: Vitest setup

`components/`
- `components/ui.tsx`: `Button`, `Panel`, `Badge`, `ErrorBox`, `Segmented`, `Page`, `INPUT`, `SELECT`
- `components/icons.tsx`: hand-drawn icons · `components/ProviderIcon.tsx`: `ProviderIcon`
- `components/Shell.tsx`: `Shell` (navigation) · `components/JobTray.tsx`: `JobTray` (running jobs)
- `components/RunMonitor.tsx`: `RunMonitor` (shared live monitor)
- `components/RunDetails.tsx`: `StepUsage`, `JobCalls`, `FailedLines`, `ReportTools`
- `components/JobsProvider.tsx`: `JobsProvider`, the one SSE stream; screens read it through `lib/jobs/jobs.ts`
- `components/ConfirmProvider.tsx`: `ConfirmProvider` · `components/PageError.tsx`: `PageError`
- `components/QuickSearch.tsx`: `QuickSearch` (Ctrl/⌘+K) · `components/SearchSelect.tsx`: `SearchSelect`
- `components/ImportProvider.tsx`: `ImportProvider` · `components/ImportSheet.tsx`: `ImportSheet`, `ImportCard`
- `components/BookCover.tsx`: `BookCover` · `components/VolumeCrumb.tsx`: `VolumeCrumb`
- `components/IssueTools.tsx`: `QaRules`, `KeepForm` · `components/CoverageNotice.tsx`: `CoverageNotice`
- `components/ExportStylePanel.tsx`: `ExportStylePanel` · `components/ReviewReportCard.tsx`: `ReviewReportCard`
- `components/RunModeSwitch.tsx`: `RunModeSwitch`, `ModeOption`
- `components/Menu.tsx`: `Menu` (actions at a point) · `components/FormDialog.tsx`: `FormDialog`
- `components/ResetDialog.tsx`: `ResetDialog`
- `components/ReferencePanel.tsx`: `ReferencePanel` · `components/NotConnected.tsx`: `NotConnected`

`lib/`: each file is tested beside it
- `lib/jobs/jobs.ts`: `JobEvent`, `useVolumeJob`, `useJobsValue` (renders only on that value), `useStopJob`
- `lib/jobs/sse.ts`: `SseParser`, `streamEvents`
- `lib/jobs/jobLog.ts`: `useJobLog`, `mergeLog` · `lib/jobs/monitor.ts`: `activity`, `modelInUse`
- `lib/jobs/volume.ts`: `PAID`, `usePlan` · `lib/jobs/status.ts`: `volumeStatus`
- `lib/jobs/outcome.ts`: `jobMessage`, `finishedNotice` (a kind that rewrites lines joins `LINE_JOBS`)
- `lib/jobs/progress.ts`: `progressText`; regexes over the core's Vietnamese progress lines: change both together
- `lib/jobs/seriesQueue.ts`: `queueQuestions` · `lib/jobs/costQuestion.ts`: `costQuestions`
- `lib/jobs/stages.ts`: `allStepsTo` · `lib/jobs/finished.ts`: `doneKind` · `lib/jobs/readiness.ts`: `useReadiness`
- `lib/text/errors.ts`: `errorText`, `errorPlace` · `lib/text/text.ts`: `stripTags` (every stored line shown as text)
- `lib/text/issueText.ts`, `lib/text/issues.ts`, `lib/text/issuePage.ts`: QA findings
- `lib/text/bible.ts`, `lib/text/reference.ts`, `lib/text/compare.ts`: wording
- `lib/text/search.ts`: `search`, `fold`, `untelex` · `lib/text/format.ts`: `usd`, `duration`
- `lib/ui/confirm.ts`, `lib/ui/theme.ts`, `lib/ui/sidebar.ts`, `lib/ui/recent.ts`: hooks
- `lib/ui/drag.ts`: `usePointerDrag`, `ghostOf` (inside the page)
- `lib/ui/stable.ts`: `useStable` (handlers)
- `lib/ui/cover.ts`: `useCoverUrl`, `useNear`, `limiter` · `lib/ui/coverScale.ts`: `scaler` (in `lib/ui/coverWorker.ts`)
- `lib/ui/hover.ts`: `markHover`
- `lib/ui/providerLogos.ts`: `logoFor` · `lib/ui/dropGuard.ts`: `guardFileDrops`
- `lib/ui/features.ts`: export style and AI review · `lib/ui/secretStore.ts`, `lib/ui/share.ts`: Settings
- `lib/desktop/sidecar.ts`: `sidecar` (address and token) · `lib/desktop/desktop.ts`: `notify`, `checkUpdate`
- `lib/desktop/drops.ts`: `onShellDrag` · `lib/desktop/update.ts`: `updateView`
- `lib/desktop/download.ts`: `saveExport` · `lib/desktop/smoke.ts`: CI
