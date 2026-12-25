# `desktop/app/` — the React UI

Talks only to the local API (`web/`). File maps: `src/AGENTS.md` (shared code) and `src/pages/AGENTS.md` (screens).

## Rules
- The shipped CSP is `style-src 'self'`: no inline `style={{…}}`, no injected `<style>`. Tailwind classes and the
  tokens in `src/index.css`; data-driven looks are predefined classes or SVG attributes. One exception, which the CSP
  allows: `el.style.transform` set on the element itself, for what follows the pointer (`lib/ui/drag.ts`, `Menu`).
- Every visible string is in `locales/vi.ts` and `locales/en.ts`. Read them cheaply:
  `grep -rn "pipeline_review" src/locales`; top-level groups `grep -nE "^  [a-zA-Z]+: \{"`.
- Confirm through `useConfirm`, never `window.confirm`; a paid job always asks with its cost first.
- Server data: `api` + `unwrap` in a TanStack query; keys start with `['volume', vid]` or `['volumes']` so
  `JobsProvider` can refresh them.
- The token lives in memory only, never in storage or a URL.
- Accessible names used by `e2e/` change together with those tests.

## Run and check
- `pnpm --dir desktop/app typecheck && pnpm --dir desktop/app lint && pnpm --dir desktop/app test`, then `build`.
- Logic worth testing goes to a pure `src/lib/` file with a `*.test.ts` beside it; component tests are `*.test.tsx`
  with `// @vitest-environment happy-dom`; whole pages over a faked sidecar: `pages/pages.test.tsx`.
- Browser development: `yomiflow serve --origin http://localhost:5173` with `VITE_API_BASE` and `VITE_API_TOKEN`
  for `pnpm --dir desktop/app dev`.
- `pnpm --dir desktop/app e2e` needs Chromium (`PW_CHROMIUM=/usr/bin/chromium`) and runs on the echo model.
- Bookshelf speed with 200 books, scrolling and dragging: `PERF=1 pnpm --dir desktop/app e2e library-perf` prints
  frame times in Chromium. What the Linux app does (shelf, editor, start-up), also before and after a change:
  `node desktop/scripts/perf_app.mjs`, with `--compare` for a second build and `--profile` for where the time goes.

ADRs: 0011, 0013.
