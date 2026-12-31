// Routes (TanStack Router, code-based; hash history because Tauri serves files, not a server).
import {
  createHashHistory,
  createRootRoute,
  createRoute,
  createRouter,
  lazyRouteComponent,
} from '@tanstack/react-router'
import { PageError } from './components/PageError'
import { Shell } from './components/Shell'
import { Library } from './pages/library/Library'
import { Volume } from './pages/volume/Volume'

// The shelf and a volume's page open first and ship in the main chunk; the other pages load
// on first visit (from disk in the app, so without a visible wait) to keep that chunk small.
const Settings = lazyRouteComponent(() => import('./pages/settings/Settings'), 'Settings')
const Monitor = lazyRouteComponent(() => import('./pages/Monitor'), 'Monitor')
const Bible = lazyRouteComponent(() => import('./pages/bible/Bible'), 'Bible')
const Editor = lazyRouteComponent(() => import('./pages/editor/Editor'), 'Editor')
const Inbox = lazyRouteComponent(() => import('./pages/Inbox'), 'Inbox')
const Tools = lazyRouteComponent(() => import('./pages/Tools'), 'Tools')
const Compare = lazyRouteComponent(() => import('./pages/Compare'), 'Compare')

const root = createRootRoute({ component: Shell })

interface EditorSearch {
  chapter?: number
  segment?: number
}

const numberSearch = (s: Record<string, unknown>): EditorSearch => {
  const out: EditorSearch = {}
  if (s.chapter !== undefined && Number.isFinite(Number(s.chapter))) out.chapter = Number(s.chapter)
  if (s.segment !== undefined && Number.isFinite(Number(s.segment))) out.segment = Number(s.segment)
  return out
}

const routes = [
  createRoute({ getParentRoute: () => root, path: '/', component: Library }),
  createRoute({ getParentRoute: () => root, path: '/settings', component: Settings }),
  createRoute({ getParentRoute: () => root, path: '/monitor', component: Monitor }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid', component: Volume }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid/bible', component: Bible, validateSearch: (s): { pair?: string } => typeof s.pair === 'string' ? { pair: s.pair } : {} }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid/editor', component: Editor, validateSearch: numberSearch }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid/inbox', component: Inbox }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid/tools', component: Tools }),
  createRoute({ getParentRoute: () => root, path: '/v/$vid/compare', component: Compare }),
]

export const router = createRouter({
  routeTree: root.addChildren(routes),
  history: createHashHistory(),
  // Navigation runs inside document.startViewTransition where the WebView has it
  // (the router checks); older WebKitGTK just navigates and the page's own fade plays.
  defaultViewTransition: true,
  defaultErrorComponent: PageError,
  // Another volume is another page: nothing typed, opened or chosen for this one stays.
  defaultRemountDeps: ({ params }) => params,
})

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router
  }
}
