---
paths:
  - desktop/app/**
  - desktop/src-tauri/**
---

# Desktop app: React UI and Tauri shell

Rules
- The shipped CSP is `style-src 'self'`: no inline `style={{…}}`, no injected `<style>`. Use Tailwind classes and the
  tokens in `desktop/app/src/index.css`; data-driven looks are predefined classes or SVG attributes.
- Every visible string is in `locales/vi.ts` and `locales/en.ts` (`desktop/app/src/`); `i18n.ts` only loads them.
- Confirm through `useConfirm`, never `window.confirm`; a paid job always asks with its cost first.
- Server data comes from the typed client `api()` + `unwrap` in a TanStack query. Query keys start with
  `['volume', vid]` or `['volumes']` so `JobsProvider` can refresh them when a job ends.
- The token lives in memory only, never in storage or a URL.
- Accessible names used by `desktop/app/e2e/` change together with those tests.

Reading the strings cheaply: both files have the same keys, so `grep -rn "pipeline_review" desktop/app/src/locales`
finds a string in both languages. Top-level groups: `grep -nE "^  [a-zA-Z]+: \{"`.

Map (`desktop/app/src/`)
- `router.tsx`: all routes
- `pages/Library.tsx`: `Shelf`, `QueueButton`, `ImportSheet`
- `pages/Volume.tsx`: `Volume` picks the panel by state: `Start`, `Running`, `Finished`; also `LastJob`, `Stepper`, `IssueRow`,
  `EstimatePanel`, `ExportActions`, `Contents`
- `pages/Editor.tsx`: `Reader` (read mode), `SegmentRow` (side by side), `TranslatorNote`, `Layers` (versions)
- `pages/Bible.tsx`: `CharacterCard`, `AddressLine`, `StyleNotes`, `Termsets`
- `pages/Tools.tsx`: `FindReplace`, `Rules`, `Suggestions`
- `pages/Settings.tsx`: `Updates`, `BudgetCard`, `SecretStore`, `ReviewDefaults`
- `pages/settings/Connections.tsx`: `ConnectionRow`, `ProviderForm`, `ChatGptSignIn`
- `pages/settings/StageModels.tsx`: `ModelPicker`
- `components/ui.tsx`: `Button`, `Panel`, `Badge`, `ErrorBox`, `Segmented`, `Page`, class strings `INPUT`, `SELECT`
- `components/JobsProvider.tsx`: the one SSE stream; `lib/jobs.ts` reads it (`useVolumeJob`, `useJustEnded`),
  `lib/sse.ts` parses it
- `components/Shell.tsx`: sidebar and navigation; job cards are `components/JobTray.tsx`
- `api/client.ts`: `api`, `unwrap`, `unwrapVoid`, `upload`, `ApiError`, type `Schemas`
- `lib/errors.ts`: `errorText` (`errors.<code>`)
- `lib/outcome.ts`: `jobMessage`, `needsReview`, `finishedNotice` (how a job ended; a new kind that rewrites lines
  joins `LINE_JOBS`)
- `lib/dropGuard.ts`: `guardFileDrops`; a page that takes dropped files keeps its own listeners
- `lib/progress.ts`: `FORMS`, regexes over the Vietnamese progress lines of the core: change both together
- `lib/issueText.ts`: `issueText`, a stored QA message in the app's language (forms: `issueText` in the locales)
- `lib/text.ts`: `stripTags`, for every stored line shown as text (tags out, `&amp;` read back)
- `lib/volume.ts`: `JobKind`, `PAID`

Logic worth testing goes to a pure `lib/*.ts` with a `*.test.ts` beside it; component tests are `*.test.tsx` with
`// @vitest-environment happy-dom`; whole pages over a faked sidecar: `pages/pages.test.tsx`, whose fixtures need every new
required API field.

Shell: `desktop/src-tauri/src/main.rs` starts the sidecar (token over stdin, waits for `READY`), and has the commands
`sidecar_info`, `update_check`, `update_install`, `notify`, mirrored in `lib/sidecar.ts` and `lib/desktop.ts`. The
capabilities file allows no file system or shell plugin.

Browser development: `yomiflow serve --origin http://localhost:5173` with `VITE_API_BASE` and `VITE_API_TOKEN` for
`pnpm --dir desktop/app dev`; the shell from source: `CONTRIBUTING.md`. `pnpm --dir desktop/app e2e` needs a
Chromium (`PW_CHROMIUM=/usr/bin/chromium`) and runs on the echo model. Also run `pnpm --dir desktop/app build`.
