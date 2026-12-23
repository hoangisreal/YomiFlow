# `lib/` — hooks and pure logic, each tested beside it (rules: `desktop/app/AGENTS.md`)

## Files
Jobs and volumes
- `jobs.ts`: `useVolumeJob`, `useStopJob` · `sse.ts`: `SseParser`, `streamEvents` · `volume.ts`: `PAID`, `usePlan`
- `outcome.ts`: `jobMessage`, `finishedNotice` (a kind that rewrites lines joins `LINE_JOBS`)
- `progress.ts`: `progressText`; regexes over the core's Vietnamese progress lines: change both together
- `seriesQueue.ts`: `queueQuestions` · `costQuestion.ts`: `costQuestions` · `stages.ts`: `allStepsTo`
- `status.ts`: `volumeStatus` · `finished.ts`: `doneKind` · `readiness.ts`: `useReadiness`
Text, issues, notebook
- `errors.ts`: `errorText` · `text.ts`: `stripTags` (every stored line shown as text)
- `issueText.ts`: `issueText` · `issues.ts`: `issueLabel` · `issuePage.ts`: `useIssuePage`
- `bible.ts`: `withNameVi`, `withTarget` · `reference.ts`: `alignedPercent` · `compare.ts`: `compareStep`
- `search.ts`: `search`, `fold`, `untelex` · `format.ts`: `usd`, `duration`
UI preferences and widgets
- `confirm.ts`: `useConfirm` · `theme.ts`: `useTheme` · `sidebar.ts`: `useSidebar` · `recent.ts`: `useRecent`
- `cover.ts`: `useCoverUrl` · `providerLogos.ts`: `logoFor` · `dropGuard.ts`: `guardFileDrops`
- `features.ts`: types and helpers for export style and AI review
- `secretStore.ts`: `recommendedStore` · `share.ts`: `shareState`
Desktop shell and sidecar
- `sidecar.ts`: `sidecar` (address and token) · `desktop.ts`: `notify`, `checkUpdate` (Rust commands)
- `update.ts`: `updateView` · `download.ts`: `saveExport` · `smoke.ts`: `runSmokeIfAsked` (CI)
