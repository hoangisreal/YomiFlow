// Shell: a paper sidebar (the app's places, the open volume's pages, recent volumes, the job cards
// at its foot) beside one scrolling <main>. The sidebar folds to an icon rail for reading
// (Ctrl/⌘+B or its button; remembered). Below 900px it is a top bar: the app's places, then the
// open volume's pages on a second row; the job cards become a bar fixed at the bottom. Folding
// and "Recent" start at 900px (the shelf, one tap away, lists the same books).
import { useQuery } from '@tanstack/react-query'
import { Link, Outlet, useRouterState } from '@tanstack/react-router'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { inDesktop } from '../lib/desktop/desktop'
import { ACTIVE as LIVE, useJobs } from '../lib/jobs/jobs'
import { guardFileDrops } from '../lib/ui/dropGuard'
import { touchRecent, useRecent } from '../lib/ui/recent'
import { isFoldShortcut, isSearchShortcut, leftPage, useSidebar } from '../lib/ui/sidebar'
import { badgeVersion, maybeAutoCheckUpdate, useUpdateState } from '../lib/desktop/update'
import { BookCover } from './BookCover'
import { BookIcon, BookOpenIcon, BooksIcon, InboxIcon, PencilIcon, PulseIcon, SearchIcon, SidebarIcon, SlidersIcon, UsersIcon } from './icons'
import { ImportCard } from './ImportSheet'
import { JobTray } from './JobTray'
import { QuickSearch } from './QuickSearch'

const NAV =
  'relative flex h-10 shrink-0 items-center gap-3 overflow-hidden rounded-lg px-3 text-sm whitespace-nowrap text-ink-muted transition-colors duration-150 hover:bg-paper-sunk hover:text-ink'
const ACTIVE = { className: 'bg-paper-sunk font-medium text-ink' }
const ICON = 'size-[18px] shrink-0'
const VOLUME_PATH = /^\/v\/(\d+)(?:\/|$)/
// The shortcut key as the keyboard labels it: ⌘ on a Mac, Ctrl elsewhere.
const MOD = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.userAgent) ? '⌘' : 'Ctrl'

export function Shell() {
  const { t } = useTranslation()
  const path = useRouterState({ select: (s) => s.location.pathname })
  const { folded, toggle } = useSidebar(path)
  const { jobs } = useJobs()
  const running = Object.values(jobs).filter((e) => LIVE.has(e.job.status)).length
  const updateState = useUpdateState()
  const updateVer = inDesktop() ? badgeVersion(updateState) : null
  // Labels fade as the rail narrows (the width clips them); screen readers still read them.
  const label = `min-w-0 truncate transition-opacity duration-200 motion-reduce:transition-none ${folded ? 'min-[900px]:opacity-0' : ''}`
  const tip = (text: string) => (folded ? text : undefined)
  // One scrolling <main> for every page: a new page starts at its top.
  const main = useRef<HTMLElement>(null)
  const vidMatch = VOLUME_PATH.exec(path)
  const vid = vidMatch ? Number(vidMatch[1]) : null
  useEffect(() => {
    // A block body on purpose: newer Chromium returns a Promise from scrollTo, and an effect
    // that returns it makes React call it as a cleanup ("destroy is not a function").
    main.current?.scrollTo({ top: 0 })
    leftPage(path)
  }, [path])
  useEffect(() => {
    if (vid !== null) touchRecent(vid)
  }, [vid])
  useEffect(() => {
    if (inDesktop()) void maybeAutoCheckUpdate()
  }, [])
  useEffect(() => guardFileDrops(window), [])
  const [searching, setSearching] = useState(false)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      // An open modal (a cost question) owns the keyboard: search opened over it could move to
      // another volume while its "Confirm" still starts the paid job of the one left behind.
      if (document.querySelector('dialog[open]')) return
      if (isSearchShortcut(e)) {
        e.preventDefault()
        setSearching(true)
      } else if (isFoldShortcut(e)) {
        e.preventDefault()
        toggle()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [toggle])
  const foldLabel = folded ? t('nav.unfold') : t('nav.fold')
  return (
    <div className="flex h-screen flex-col bg-paper text-ink min-[900px]:flex-row">
      <aside
        className={`flex shrink-0 items-center gap-4 border-b max-[899px]:flex-wrap border-line px-5 py-2 min-[900px]:flex-col min-[900px]:items-stretch min-[900px]:gap-0 min-[900px]:overflow-x-hidden min-[900px]:overflow-y-auto min-[900px]:border-r min-[900px]:border-b-0 min-[900px]:py-7 min-[900px]:transition-[width,padding] min-[900px]:duration-300 min-[900px]:ease-[cubic-bezier(0.2,0,0,1)] motion-reduce:transition-none ${
          folded ? 'min-[900px]:w-16 min-[900px]:px-2.5' : 'min-[900px]:w-[220px] min-[900px]:px-4.5'
        }`}
      >
        <Link
          to="/"
          title={tip(t('app.name'))}
          className="relative shrink-0 rounded-lg font-serif text-2xl font-semibold tracking-tight whitespace-nowrap min-[900px]:mb-5 min-[900px]:h-9 min-[900px]:px-3"
        >
          <span className={label}>{t('app.name')}</span>
          {/* The monogram takes the name's place on the rail. */}
          <span
            aria-hidden
            className={`absolute inset-y-0 left-0 hidden w-11 items-center justify-center transition-opacity duration-200 motion-reduce:transition-none min-[900px]:flex ${folded ? 'opacity-100' : 'pointer-events-none opacity-0'}`}
          >
            {t('app.name').charAt(0)}
          </span>
        </Link>
        <nav aria-label={t('nav.main')} className="flex gap-1 min-[900px]:flex-col">
          <button
            type="button"
            onClick={() => setSearching(true)}
            aria-keyshortcuts="Control+K Meta+K"
            title={`${t('nav.search')} (${MOD}+K)`}
            className={NAV}
          >
            <SearchIcon className={ICON} />
            <span className={`flex-1 text-left ${label}`}>{t('nav.search')}</span>
            <kbd aria-hidden className={`rounded border border-line px-1 text-[10px] max-[899px]:hidden ${label}`}>
              {MOD} K
            </kbd>
          </button>
          <Link to="/" className={NAV} activeProps={ACTIVE} activeOptions={{ exact: true }} title={tip(t('nav.library'))}>
            <BooksIcon className={ICON} />
            <span className={label}>{t('nav.library')}</span>
          </Link>
          <Link
            to="/monitor"
            className={NAV}
            activeProps={ACTIVE}
            title={tip(t('nav.monitor'))}
            aria-label={running > 0 ? `${t('nav.monitor')} (${running})` : undefined}
          >
            <PulseIcon className={ICON} />
            <span className={`flex-1 ${label}`}>{t('nav.monitor')}</span>
            {running > 0 && (
              <span
                aria-hidden
                className={`rounded-full bg-amber-soft px-1.5 text-[11px] font-semibold text-amber ${label}`}
              >
                {running}
              </span>
            )}
          </Link>
          <Link
            to="/settings"
            className={NAV}
            activeProps={ACTIVE}
            title={tip(updateVer ? `${t('nav.settings')} · ${t('update.badgeSr', { version: updateVer })}` : t('nav.settings'))}
          >
            <SlidersIcon className={ICON} />
            <span className={`flex-1 ${label}`}>{t('nav.settings')}</span>
            {updateVer && (
              <>
                <span aria-hidden className={`size-2 shrink-0 rounded-full bg-amber ${label}`} />
                <span
                  aria-hidden
                  className={`absolute top-2 left-7 size-2 rounded-full bg-amber transition-opacity duration-200 max-[899px]:hidden ${folded ? '' : 'opacity-0'}`}
                />
                <span className="sr-only">{t('update.badgeSr', { version: updateVer })}</span>
              </>
            )}
          </Link>
        </nav>
        {vid !== null && <VolumeNav vid={vid} folded={folded} label={label} tip={tip} />}
        <Recent current={vid} folded={folded} label={label} tip={tip} />
        <div className="contents min-[900px]:mt-auto min-[900px]:flex min-[900px]:flex-col min-[900px]:gap-2">
          <ImportCard folded={folded} />
          <JobTray folded={folded} />
        </div>
        <button
          type="button"
          onClick={toggle}
          aria-expanded={!folded}
          aria-keyshortcuts="Control+B Meta+B"
          title={`${foldLabel} (${MOD}+B)`}
          className={`${NAV} mt-2 max-[899px]:hidden`}
        >
          <SidebarIcon className={ICON} />
          <span className={label}>{foldLabel}</span>
        </button>
      </aside>
      {/* relative: an sr-only element in a long page is placed in here, not in the window, which it
          made taller than the app (an empty screen below, once something scrolled there). */}
      <main ref={main} className="relative min-h-0 min-w-0 flex-1 overflow-y-auto max-[899px]:pb-16">
        <Outlet />
      </main>
      <QuickSearch open={searching} onClose={() => setSearching(false)} vid={vid} />
    </div>
  )
}

interface SectionProps {
  folded: boolean
  label: string
  tip: (text: string) => string | undefined
}

/** A titled group of sidebar links; on the rail the title gives way to a rule. */
function Section({
  title,
  label,
  narrow = false,
  children,
}: {
  title: string
  label: string
  narrow?: boolean // kept below 900px, as a scrolling row under the places
  children: ReactNode
}) {
  const small = narrow
    ? 'max-[899px]:mt-0 max-[899px]:-mx-1 max-[899px]:basis-full max-[899px]:flex-row max-[899px]:overflow-x-auto'
    : 'max-[899px]:hidden'
  return (
    <section aria-label={title} className={`mt-6 flex flex-col gap-0.5 ${small}`}>
      {/* Not a heading: the page's own headings stay the only ones (the section is labelled). */}
      <p aria-hidden className={`mb-1 h-4 px-3 text-[11px] font-medium tracking-wider whitespace-nowrap text-ink-muted uppercase max-[899px]:hidden ${label}`}>
        {title}
      </p>
      {children}
    </section>
  )
}

/** The open volume's pages, so moving between them never goes back through its overview. */
function VolumeNav({ vid, folded, label, tip }: SectionProps & { vid: number }) {
  const { t } = useTranslation()
  // Same query as the volume page and the crumbs: no request of its own there.
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  const params = { vid: String(vid) }
  const issues = summary.data?.open_issues ?? 0
  const issuesText = t('nav.issues', { count: issues })
  return (
    <Section title={summary.data?.volume.title ?? t('nav.volume')} label={label} narrow>
      <Link to="/v/$vid" params={params} className={NAV} activeProps={ACTIVE} activeOptions={{ exact: true }} title={tip(t('nav.overview'))}>
        <BookIcon className={ICON} />
        <span className={label}>{t('nav.overview')}</span>
      </Link>
      <Link to="/v/$vid/editor" params={params} className={NAV} activeProps={ACTIVE} title={tip(t('nav.translation'))}>
        <BookOpenIcon className={ICON} />
        <span className={label}>{t('nav.translation')}</span>
      </Link>
      <Link to="/v/$vid/bible" params={params} className={NAV} activeProps={ACTIVE} title={tip(t('nav.notebook'))}>
        <UsersIcon className={ICON} />
        <span className={label}>{t('nav.notebook')}</span>
      </Link>
      <Link
        to="/v/$vid/inbox"
        params={params}
        className={NAV}
        activeProps={ACTIVE}
        title={tip(issues ? `${t('nav.inbox')} · ${issuesText}` : t('nav.inbox'))}
      >
        <InboxIcon className={ICON} />
        <span className={`flex-1 ${label}`}>{t('nav.inbox')}</span>
        {issues > 0 && (
          <>
            <span aria-hidden className={`rounded-full bg-amber-soft px-1.5 text-[11px] font-semibold text-amber tabular-nums ${label}`}>
              {issues}
            </span>
            {/* On the rail, a dot on the icon says there is something to look at. */}
            <span aria-hidden className={`absolute top-2 left-7 size-2 rounded-full bg-amber transition-opacity duration-200 ${folded ? '' : 'opacity-0'}`} />
            <span className="sr-only">{issuesText}</span>
          </>
        )}
      </Link>
      <Link to="/v/$vid/tools" params={params} className={NAV} activeProps={ACTIVE} title={tip(t('nav.tools'))}>
        <PencilIcon className={ICON} />
        <span className={label}>{t('nav.tools')}</span>
      </Link>
    </Section>
  )
}

/** Volumes opened lately (not the open one), with their covers; gone ones drop out. */
function Recent({ current, label }: SectionProps & { current: number | null }) {
  const { t } = useTranslation()
  const recent = useRecent().filter((v) => v !== current)
  // Same query as the shelf: no request of its own there.
  const volumes = useQuery({
    queryKey: ['volumes'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes')),
    enabled: recent.length > 0,
  })
  const byId = new Map((volumes.data ?? []).map((v) => [v.id, v]))
  const shown = recent.flatMap((id) => byId.get(id) ?? []).slice(0, 3)
  if (!shown.length) return null
  return (
    <Section title={t('nav.recent')} label={label}>
      {shown.map((v) => (
        <Link
          key={v.id}
          to="/v/$vid"
          params={{ vid: String(v.id) }}
          className={`${NAV} h-12 px-2`}
          title={`${t('cover.volume', { n: v.ordinal })} · ${v.title} · ${v.series_name}`}
        >
          <BookCover volumeId={v.id} bookHash={v.source_sha256} seriesName={v.series_name} ordinal={v.ordinal} hasCover={v.has_cover} size="thumb" className="w-7!" />
          <span className={`text-[13px] ${label}`}>
            {t('cover.volume', { n: v.ordinal })} · {v.title}
          </span>
        </Link>
      ))}
    </Section>
  )
}
