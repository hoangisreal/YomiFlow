# `lib/` — hooks and pure logic, each tested beside it (rules: `desktop/app/AGENTS.md`)

## Files
Jobs and volumes
- `jobs/jobs.ts`: `useVolumeJob`, `useStopJob` · `jobs/sse.ts`: `SseParser`, `streamEvents`
- `jobs/volume.ts`: `PAID`, `usePlan` · `jobs/status.ts`: `volumeStatus` · `jobs/readiness.ts`: `useReadiness`
- `jobs/outcome.ts`: `jobMessage`, `finishedNotice` (a kind that rewrites lines joins `LINE_JOBS`)
- `jobs/progress.ts`: `progressText`; regexes over the core's Vietnamese progress lines: change both together
- `jobs/seriesQueue.ts`: `queueQuestions` · `jobs/costQuestion.ts`: `costQuestions`
- `jobs/stages.ts`: `allStepsTo` · `jobs/finished.ts`: `doneKind`

Text, issues, notebook
- `text/errors.ts`: `errorText` · `text/text.ts`: `stripTags` (every stored line shown as text)
- `text/issueText.ts`: `issueText` · `text/issues.ts`: `issueLabel` · `text/issuePage.ts`: `useIssuePage`
- `text/bible.ts`: `withNameVi`, `withTarget` · `text/reference.ts`: `alignedPercent`
- `text/compare.ts`: `compareStep` · `text/search.ts`: `search`, `fold`, `untelex`
- `text/format.ts`: `usd`, `duration`

UI preferences and widgets
- `ui/confirm.ts`: `useConfirm` · `ui/theme.ts`: `useTheme` · `ui/sidebar.ts`: `useSidebar`
- `ui/recent.ts`: `useRecent` · `ui/cover.ts`: `useCoverUrl` · `ui/providerLogos.ts`: `logoFor`
- `ui/dropGuard.ts`: `guardFileDrops` · `ui/features.ts`: types and helpers for export style and AI review
- `ui/secretStore.ts`: `recommendedStore` · `ui/share.ts`: `shareState`

Desktop shell and sidecar
- `desktop/sidecar.ts`: `sidecar` (address and token) · `desktop/desktop.ts`: `notify`, `checkUpdate` (Rust commands)
- `desktop/update.ts`: `updateView` · `desktop/download.ts`: `saveExport`
- `desktop/smoke.ts`: `runSmokeIfAsked` (CI)
