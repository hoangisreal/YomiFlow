import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { RouterProvider } from '@tanstack/react-router'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './i18n'
import './index.css'
import { ConfirmProvider } from './components/ConfirmProvider'
import { ImportProvider } from './components/ImportProvider'
import { JobsProvider } from './components/JobsProvider'
import { router } from './router'
import { runSmokeIfAsked } from './lib/desktop/smoke'
import { initTheme } from './lib/ui/theme'

initTheme()

// A pending question is answered "no" whenever the router changes page (ConfirmProvider); a
// reload of the same page (router.invalidate, the error screen's retry) keeps it.
const onNavigate = (leave: () => void) =>
  router.subscribe('onBeforeNavigate', (e) => {
    if (e.hrefChanged) leave()
  })

void runSmokeIfAsked()

const queryClient = new QueryClient({
  // The core is local: retry little, and let SSE events drive refreshes instead of polling.
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 5_000 } },
})

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <JobsProvider>
        <ConfirmProvider onNavigate={onNavigate}>
          <ImportProvider>
            <RouterProvider router={router} />
          </ImportProvider>
        </ConfirmProvider>
      </JobsProvider>
    </QueryClientProvider>
  </StrictMode>,
)
