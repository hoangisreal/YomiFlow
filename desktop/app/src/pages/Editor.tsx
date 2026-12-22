// Translation view. "Đọc" reads the chapter as a book with
// flagged lines marked; clicking a paragraph opens the same edit row as "Song song", the
// bilingual EN | VI rows. Hand edits lock the line (human_locked) so no machine run overwrites
// it. Ctrl+Enter saves and moves on. Reading comes first: Vietnamese in the serif at reading
// size, English muted beside it, quiet chrome.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useBlocker, useNavigate, useSearch } from '@tanstack/react-router'
import { memo, useCallback, useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../api/client'
import { BookCover } from '../components/BookCover'
import { ArrowLeftIcon, ChevronLeftIcon, ChevronRightIcon, LockIcon } from '../components/icons'
import { Button, ErrorBox, Loading, SELECT_SM, StatusChip, TEXTAREA } from '../components/ui'
import { useConfirm } from '../lib/confirm'
import { issueLabel, originLabel } from '../lib/issues'
import { issueText } from '../lib/issueText'
import { stripTags } from '../lib/text'
import { estimateRows, plainChapterTitle, useVid } from '../lib/volume'

type SegmentView = Schemas['SegmentView']
type Mode = 'read' | 'side'
// An unsaved edit: base = the server text it started from (to spot a job rewriting it meanwhile).
type Draft = { text: string; base: string }
type Drafts = ReadonlyMap<number, Draft>
// Stable (useCallback): rows are memoised, so a keystroke re-renders only the row being typed
// in, not the hundreds of others in the chapter (measured 47–110 ms per key before).
type SetDraft = (sid: number, d: Draft | null | ((current: Draft | null) => Draft | null)) => void
type Chapter = Schemas['ChapterRow']
type VolumeRow = Schemas['VolumeRow']

// Long chapters: the browser skips layout and paint of rows off screen (no virtualisation
// library needed, §5.4); 120px is the size it assumes for a row it has not laid out yet.
const LAZY_ROW = '[content-visibility:auto] [contain-intrinsic-size:auto_120px]'
// The translation box: frame and fill come per state (two border colours in one class list
// would leave the winner to stylesheet order), the rest is the shared input look.
const EDIT_BOX =
  'text-reading-vi w-full resize-y rounded-[10px] border p-3 text-ink placeholder:text-ink-muted/70 transition-colors duration-150 focus:outline-none focus-visible:outline-2 focus-visible:outline-focus'

function ModeSwitch({ mode, onChange }: { mode: Mode; onChange: (m: Mode) => void }) {
  const { t } = useTranslation()
  return (
    <div role="group" aria-label={t('reader.mode')} className="inline-flex rounded-full border border-line bg-paper p-1">
      {(['read', 'side'] as const).map((m) => (
        <button
          key={m}
          type="button"
          aria-pressed={mode === m}
          onClick={() => onChange(m)}
          className={`h-8 rounded-full px-3.5 text-[13px] font-medium transition-colors duration-150 ${mode === m ? 'bg-moss text-on-moss' : 'text-ink-muted hover:text-ink'}`}
        >
          {t(`reader.${m}`)}
        </button>
      ))}
    </div>
  )
}

/** The sticky top bar (§5.4): back to the volume, its cover, series · volume, chapter, tools. */
function EditorBar({ vol, chapter, children }: { vol: VolumeRow; chapter: string | undefined; children: ReactNode }) {
  const { t } = useTranslation()
  return (
    // Opaque, no backdrop-blur: blurring what scrolls under it cost a full re-blur every frame.
    <div className="sticky top-0 z-10 border-b border-line bg-paper">
      <div className="mx-auto flex max-w-[1120px] flex-wrap items-center gap-x-4 gap-y-2 px-5 py-3 lg:px-12">
        <Link
          to="/v/$vid"
          params={{ vid: String(vol.id) }}
          aria-label={vol.title}
          className="-ml-2 inline-flex size-11 shrink-0 items-center justify-center rounded-full text-ink-muted hover:bg-paper-sunk hover:text-ink"
        >
          <ArrowLeftIcon />
        </Link>
        <BookCover volumeId={vol.id} seriesName={vol.series_name} ordinal={vol.ordinal} size="thumb" />
        <div className="min-w-0 flex-1 basis-40">
          <p className="truncate text-xs text-ink-muted">
            {vol.series_name} · {t('cover.volume', { n: vol.ordinal })}
          </p>
          <p className="truncate text-sm font-semibold">{chapter ?? t('editor.title')}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3">{children}</div>
      </div>
    </div>
  )
}

// "Aa": the reader's own typography, kept on this computer.
interface Typo {
  size: 's' | 'm' | 'l' | 'xl'
  leading: 'tight' | 'normal' | 'loose'
  font: 'serif' | 'sans'
}
const TYPO_KEY = 'yomiflow.reader'
const DEFAULT_TYPO: Typo = { size: 'm', leading: 'normal', font: 'serif' }

function loadTypo(): Typo {
  try {
    return { ...DEFAULT_TYPO, ...(JSON.parse(localStorage.getItem(TYPO_KEY) ?? '{}') as Partial<Typo>) }
  } catch {
    return DEFAULT_TYPO
  }
}

function TypoPanel({ typo, onChange }: { typo: Typo; onChange: (t: Typo) => void }) {
  const { t } = useTranslation()
  const opt = (key: keyof Typo, values: Typo[keyof Typo][]) => (
    <div className="flex items-center gap-2">
      <span className="w-20 text-ink-muted">{t(`reader.typo.${key}`)}</span>
      {values.map((v) => (
        <button
          key={v}
          type="button"
          aria-pressed={typo[key] === v}
          onClick={() => onChange({ ...typo, [key]: v })}
          className={`h-8 rounded-full border px-3 whitespace-nowrap transition-colors duration-150 ${typo[key] === v ? 'border-moss bg-moss text-on-moss' : 'border-line hover:bg-paper-sunk'}`}
        >
          {t(`reader.typo.${String(v)}`)}
        </button>
      ))}
    </div>
  )
  return (
    <div className="absolute right-0 z-20 mt-2 w-max animate-pop space-y-2 rounded-(--radius-card) border border-line bg-paper-raised p-4 text-sm shadow-lg">
      {opt('size', ['s', 'm', 'l', 'xl'])}
      {opt('leading', ['tight', 'normal', 'loose'])}
      {opt('font', ['serif', 'sans'])}
    </div>
  )
}

/** Edits not saved yet, by line; the setter is stable (see `SetDraft`). */
function useDrafts(): [Drafts, SetDraft] {
  const [drafts, setDrafts] = useState<Drafts>(new Map())
  const setDraft = useCallback<SetDraft>(
    (sid, d) =>
      setDrafts((prev) => {
        const value = typeof d === 'function' ? d(prev.get(sid) ?? null) : d
        const next = new Map(prev)
        if (value) next.set(sid, value)
        else next.delete(sid)
        return next
      }),
    [],
  )
  return [drafts, setDraft]
}

const isUnsaved = (d: Draft) => d.text !== d.base

/** What is left to save once `sent` is stored as `stored`: the words typed meanwhile, if any. */
const afterSave = (sent: string, stored: string) => (current: Draft | null): Draft | null =>
  current && current.text !== sent ? { text: current.text, base: stored } : null

function Reader({
  vol,
  chapters,
  chapter,
  chapterIssues,
  rows,
  loading,
  error,
  onRetry,
  focus,
  drafts,
  setDraft,
  noteDrafts,
  setNoteDraft,
  onSide,
  notesOn,
}: {
  vol: VolumeRow
  chapters: Chapter[]
  chapter: number | undefined
  chapterIssues: ReadonlyMap<number, number>
  rows: SegmentView[]
  loading: boolean
  error: unknown
  onRetry: () => void
  focus: number | undefined
  drafts: Drafts
  setDraft: SetDraft
  noteDrafts: Drafts
  setNoteDraft: SetDraft
  onSide: () => void
  notesOn: boolean
}) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  const vid = vol.id
  const [open, setOpen] = useState<number | null>(focus ?? null)
  const [typo, setTypo] = useState<Typo>(loadTypo)
  const [panel, setPanel] = useState(false)
  const [issueCursor, setIssueCursor] = useState(-1)
  useEffect(() => {
    localStorage.setItem(TYPO_KEY, JSON.stringify(typo))
  }, [typo])
  useEffect(() => {
    if (focus && rows.length) document.getElementById(`para-${focus}`)?.scrollIntoView({ block: 'center' })
  }, [focus, rows.length])
  const currentIdx = chapters.findIndex((c) => c.id === chapter)
  const current = currentIdx >= 0 ? chapters[currentIdx] : undefined
  const prevChapter = currentIdx > 0 ? chapters[currentIdx - 1] : undefined
  const nextChapter = currentIdx >= 0 && currentIdx < chapters.length - 1 ? chapters[currentIdx + 1] : undefined
  const currentTitle = current?.title ? plainChapterTitle(current.title) : undefined
  const flaggedRows = rows.filter((r) => r.issues.length > 0)
  const flagged = flaggedRows.length
  const nextIssueChapter = findNextIssueChapter(chapters, chapter, chapterIssues)
  const jumpNextIssue = () => {
    if (flaggedRows.length > 0) {
      const nextIdx = (issueCursor + 1) % flaggedRows.length
      const target = flaggedRows[nextIdx]
      setIssueCursor(nextIdx)
      if (target) {
        setOpen(target.segment.id)
        document.getElementById(`para-${target.segment.id}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      }
      return
    }
    if (nextIssueChapter !== undefined) {
      setIssueCursor(-1)
      void navigate({ to: '/v/$vid/editor', params: { vid: String(vid) }, search: { chapter: nextIssueChapter } })
    }
  }

  return (
    <>
      <EditorBar vol={vol} chapter={currentTitle}>
        {(flagged > 0 || nextIssueChapter !== undefined) && (
          <Button variant="ghost" size="sm" onClick={jumpNextIssue}>
            <span className="size-2 rounded-full bg-amber" aria-hidden />
            {flagged > 0 ? `${t('reader.flagged', { count: flagged })} · ${t('reader.nextIssue')}` : t('reader.nextIssue')}
          </Button>
        )}
        <ModeSwitch mode="read" onChange={(m) => m === 'side' && onSide()} />
        <div className="relative">
          <Button variant="ghost" size="sm" aria-expanded={panel} onClick={() => setPanel(!panel)} aria-label={t('reader.typo.title')}>
            Aa
          </Button>
          {panel && <TypoPanel typo={typo} onChange={setTypo} />}
        </div>
      </EditorBar>
      <div className="mx-auto grid max-w-[1120px] animate-rise gap-10 px-5 py-8 md:grid-cols-[13.5rem_1fr] lg:px-12">
        <nav aria-label={t('editor.chapter')} className="text-sm">
          <p className="mb-2 px-2 text-overline text-ink-muted">{t('volume.chapters')}</p>
          <ol className="space-y-0.5">
            {chapters.map((c) => {
              const count = chapterIssues.get(c.id) ?? 0
              return (
                <li key={c.id}>
                  <button
                    type="button"
                    aria-current={c.id === chapter ? 'page' : undefined}
                    onClick={() => {
                      setIssueCursor(-1)
                      void navigate({ to: '/v/$vid/editor', params: { vid: String(vid) }, search: { chapter: c.id } })
                    }}
                    className={`flex min-h-9 w-full items-center justify-between gap-2 rounded-lg px-2 py-1.5 text-left transition-colors duration-150 ${c.id === chapter ? 'bg-paper-sunk font-medium text-ink' : 'text-ink-muted hover:bg-paper-sunk hover:text-ink'}`}
                  >
                    <span className="min-w-0 truncate">{plainChapterTitle(c.title) || `#${c.ordinal}`}</span>
                    {count > 0 && (
                      <span
                        title={t('reader.chapterIssues', { count })}
                        className="shrink-0 rounded-full bg-amber-soft px-1.5 text-[11px] font-semibold text-amber tabular-nums"
                      >
                        {count}
                      </span>
                    )}
                  </button>
                </li>
              )
            })}
          </ol>
        </nav>
        <article className="reader min-w-0" data-size={typo.size} data-leading={typo.leading} data-font={typo.font}>
          <h1 className="mb-6 text-title">{currentTitle ?? t('editor.title')}</h1>
          {loading && <Loading />}
          {error !== null && <ErrorBox error={error} onRetry={onRetry} />}
          <div className="space-y-3">
            {rows.map((v, idx) => (
              <Paragraph
                key={v.segment.id}
                view={v}
                vid={vid}
                draft={drafts.get(v.segment.id) ?? null}
                isOpen={open === v.segment.id}
                nextId={rows[idx + 1]?.segment.id ?? null}
                setOpen={setOpen}
                setDraft={setDraft}
                noteDraft={noteDrafts.get(v.segment.id) ?? null}
                setNoteDraft={setNoteDraft}
                notesOn={notesOn}
              />
            ))}
          </div>
          <p className="mt-8 text-sm text-ink-muted">{t('reader.hint')}</p>
          <ChapterPager vid={vid} prev={prevChapter} next={nextChapter} onMove={() => setIssueCursor(-1)} />
        </article>
      </div>
    </>
  )
}

function findNextIssueChapter(
  chapters: readonly Chapter[],
  currentId: number | undefined,
  counts: ReadonlyMap<number, number>,
): number | undefined {
  if (!chapters.length) return undefined
  const idx = chapters.findIndex((c) => c.id === currentId)
  for (let i = 1; i <= chapters.length; i += 1) {
    const ch = chapters[(idx + i) % chapters.length]
    if (ch && ch.id !== currentId && (counts.get(ch.id) ?? 0) > 0) return ch.id
  }
  return undefined
}

function ChapterPager({
  vid,
  prev,
  next,
  onMove,
}: {
  vid: number
  prev: Chapter | undefined
  next: Chapter | undefined
  onMove: () => void
}) {
  const { t } = useTranslation()
  if (!prev && !next) return null
  return (
    <div className="mt-8 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-5">
      {prev ? (
        <Link
          to="/v/$vid/editor"
          params={{ vid: String(vid) }}
          search={{ chapter: prev.id }}
          onClick={onMove}
          className="inline-flex h-10 max-w-full items-center gap-2 rounded-full border border-line px-4 text-sm font-medium text-ink hover:bg-paper-sunk"
        >
          <ChevronLeftIcon className="size-4 shrink-0" />
          <span className="truncate">{t('reader.prevChapter')}: {plainChapterTitle(prev.title) || `#${prev.ordinal}`}</span>
        </Link>
      ) : (
        <span />
      )}
      {next && (
        <Link
          to="/v/$vid/editor"
          params={{ vid: String(vid) }}
          search={{ chapter: next.id }}
          onClick={onMove}
          className="inline-flex h-10 max-w-full items-center gap-2 rounded-full border border-line px-4 text-sm font-medium text-ink hover:bg-paper-sunk"
        >
          <span className="truncate">{t('reader.nextChapter')}: {plainChapterTitle(next.title) || `#${next.ordinal}`}</span>
          <ChevronRightIcon className="size-4 shrink-0" />
        </Link>
      )}
    </div>
  )
}

// One paragraph of the reader. Memoised: its props only change when this paragraph's own
// draft, text or open state does, so typing elsewhere skips it.
const Paragraph = memo(function Paragraph({
  view: v,
  vid,
  draft,
  isOpen,
  nextId,
  setOpen,
  setDraft,
  noteDraft,
  setNoteDraft,
  notesOn,
}: {
  view: SegmentView
  vid: number
  draft: Draft | null
  isOpen: boolean
  nextId: number | null
  setOpen: (sid: number | null) => void
  setDraft: SetDraft
  noteDraft: Draft | null
  setNoteDraft: SetDraft
  notesOn: boolean
}) {
  const { t } = useTranslation()
  const sid = v.segment.id
  const unsaved = draft !== null && draft.text !== (v.translation?.text ?? '')
  const text = unsaved ? draft.text : v.translation?.text
  const flag = v.issues.length > 0
  const toggle = () => setOpen(isOpen ? null : sid)
  return (
    // The -ml-3 sits on this box, not on the <p>: content-visibility clips what overflows the
    // box, so a closed paragraph lost the left edge of its tint and sat 12px off the open one.
    <div id={`para-${sid}`} className={`-ml-3 ${isOpen ? '' : LAZY_ROW}`}>
      <p
        role="button"
        tabIndex={0}
        aria-expanded={isOpen}
        onClick={toggle}
        onKeyDown={(e) => (e.key === 'Enter' || e.key === ' ') && (e.preventDefault(), toggle())}
        className={`reader-text cursor-text rounded-lg px-3 py-1 transition-colors duration-150 ${flag ? 'bg-amber-soft/60 shadow-[inset_2px_0_0_var(--color-amber)]' : ''} ${isOpen ? 'bg-paper-sunk' : 'hover:bg-paper-sunk/60'} ${text ? '' : 'text-ink-muted italic'}`}
      >
        {text ? stripTags(text) : v.segment.plain_text}
        {(unsaved || (noteDraft !== null && isUnsaved(noteDraft))) && !isOpen && (
          <span className="ml-2 align-middle font-sans text-xs text-amber">{t('reader.unsaved')}</span>
        )}
      </p>
      {/* The note reads under its paragraph, small, as the footnote will in the book. */}
      {v.translator_note && !isOpen && (
        <p className="px-3 pt-0.5 font-sans text-xs text-ink-muted">
          <span className="font-medium">{t('editor.note')}:</span> {v.translator_note}
        </p>
      )}
      {isOpen && (
        <ul className="my-3">
          <SegmentRow
            view={v}
            vid={vid}
            focused
            edit={draft}
            setDraft={setDraft}
            noteEdit={noteDraft}
            setNoteDraft={setNoteDraft}
            onNext={() => setOpen(nextId)}
            notesOn={notesOn}
          />
        </ul>
      )}
    </div>
  )
})

export function Editor() {
  const { t } = useTranslation()
  const vid = useVid()
  const navigate = useNavigate()
  const search = useSearch({ strict: false }) as { chapter?: number; segment?: number }
  const [onlyIssues, setOnlyIssues] = useState(false)
  const [showRuby, setShowRuby] = useState(false)
  const [sideIssueCursor, setSideIssueCursor] = useState(-1)
  // "Bản in thử": read the translation as a book by default; the side-by-side rows
  // are one click away for line-by-line work.
  const [mode, setMode] = useState<Mode>('read')
  const summary = useQuery({
    queryKey: ['volume', vid, 'summary'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}', { params: { path: { vid } } })),
  })
  // Unsaved edits live here, not in the rows: closing a paragraph, switching chapter or view
  // unmounts the row, and a half-typed edit (of a line or of its note) must survive that.
  const [drafts, setDraft] = useDrafts()
  const [noteDrafts, setNoteDraft] = useDrafts()
  const unsavedLines = new Set(
    [...drafts, ...noteDrafts].filter(([, d]) => isUnsaved(d)).map(([sid]) => sid),
  ).size
  // Leaving the editor (back arrow, notebook link, Alt+Left, closing the window) would drop
  // the drafts without a word; switching chapter or view keeps them, so only leaving asks.
  const confirm = useConfirm()
  useBlocker({
    shouldBlockFn: async ({ current, next }) =>
      unsavedLines > 0 &&
      next.pathname !== current.pathname &&
      !(await confirm(t('editor.leaveUnsaved', { count: unsavedLines }), { leaving: true })),
    enableBeforeUnload: () => unsavedLines > 0,
  })
  // A link to a line without its chapter (e.g. from an issue list): find the chapter owning it
  // instead of opening chapter 1, where the line is not.
  const needOwner = search.chapter === undefined && search.segment !== undefined
  const owner = useQuery({
    enabled: needOwner,
    queryKey: ['volume', vid, 'segment-chapter', search.segment],
    queryFn: async () => {
      const all = unwrap(await (await api()).GET('/api/v1/volumes/{vid}/segments', { params: { path: { vid } } }))
      return all.find((r) => r.segment.id === search.segment)?.segment.chapter_id ?? null
    },
  })
  const resolving = needOwner && owner.isPending
  const chapter = search.chapter ?? (resolving ? undefined : (owner.data ?? summary.data?.chapters[0]?.id))
  // Shared with the notebook page (same key): only whether translator's notes are on is read.
  const bible = useQuery({
    queryKey: ['volume', vid, 'bible'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/bible', { params: { path: { vid } } })),
  })
  const notesOn = bible.data?.bible.translator_notes ?? false
  const segs = useQuery({
    enabled: chapter !== undefined,
    queryKey: ['volume', vid, 'segments', chapter],
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/segments', {
          params: { path: { vid }, query: { chapter } },
        }),
      ),
  })

  // Once per target: the lines are refetched after every save, and scrolling again then would
  // throw the reader back to the line the link named.
  const scrolledTo = useRef<number | null>(null)
  useEffect(() => {
    if (!search.segment) scrolledTo.current = null
    else if (segs.data && scrolledTo.current !== search.segment) {
      const row = document.getElementById(`seg-${search.segment}`)
      if (!row) return
      scrolledTo.current = search.segment
      row.scrollIntoView({ block: 'center' })
    }
  }, [search.segment, segs.data])

  if (summary.isPending || resolving) return <Loading className="p-8" />
  if (summary.isError) return <div className="p-8"><ErrorBox error={summary.error} /></div>
  const rows = (segs.data ?? []).filter((v) => !onlyIssues || v.issues.length > 0)
  const chapters = summary.data.chapters
  const chapterIssues = new Map(
    summary.data.chapter_progress.map((p) => [p.chapter_id, p.open_issues ?? 0]),
  )
  const currentIdx = chapters.findIndex((c) => c.id === chapter)
  const current = currentIdx >= 0 ? chapters[currentIdx] : undefined
  const prevChapter = currentIdx > 0 ? chapters[currentIdx - 1] : undefined
  const nextChapter = currentIdx >= 0 && currentIdx < chapters.length - 1 ? chapters[currentIdx + 1] : undefined
  const flaggedSide = (segs.data ?? []).filter((v) => v.issues.length > 0)
  const nextIssueChapter = findNextIssueChapter(chapters, chapter, chapterIssues)
  const jumpSideIssue = () => {
    if (flaggedSide.length > 0) {
      const nextIdx = (sideIssueCursor + 1) % flaggedSide.length
      setSideIssueCursor(nextIdx)
      const target = flaggedSide[nextIdx]
      if (target) document.getElementById(`seg-${target.segment.id}`)?.scrollIntoView({ block: 'center', behavior: 'smooth' })
      return
    }
    if (nextIssueChapter !== undefined) {
      setSideIssueCursor(-1)
      void navigate({ to: '/v/$vid/editor', params: { vid: String(vid) }, search: { chapter: nextIssueChapter } })
    }
  }

  if (mode === 'read') {
    return (
      <Reader
        vol={summary.data.volume}
        chapters={chapters}
        chapter={chapter}
        chapterIssues={chapterIssues}
        rows={segs.data ?? []}
        loading={segs.isPending}
        error={segs.isError ? segs.error : null}
        onRetry={() => void segs.refetch()}
        focus={search.segment}
        drafts={drafts}
        setDraft={setDraft}
        noteDrafts={noteDrafts}
        setNoteDraft={setNoteDraft}
        onSide={() => setMode('side')}
        notesOn={notesOn}
      />
    )
  }

  return (
    <>
      <EditorBar vol={summary.data.volume} chapter={current?.title ? plainChapterTitle(current.title) : undefined}>
        {(flaggedSide.length > 0 || nextIssueChapter !== undefined) && (
          <Button variant="ghost" size="sm" onClick={jumpSideIssue}>
            <span className="size-2 rounded-full bg-amber" aria-hidden />
            {flaggedSide.length > 0 ? `${t('reader.flagged', { count: flaggedSide.length })} · ${t('reader.nextIssue')}` : t('reader.nextIssue')}
          </Button>
        )}
        <ModeSwitch mode={mode} onChange={setMode} />
        <label>
          <span className="sr-only">{t('editor.chapter')}</span>
          <select
            value={chapter ?? ''}
            onChange={(e) => {
              setSideIssueCursor(-1)
              void navigate({ to: '/v/$vid/editor', params: { vid: String(vid) }, search: { chapter: Number(e.target.value) } })
            }}
            className={`${SELECT_SM} max-w-60`}
          >
            {chapters.map((c) => {
              const count = chapterIssues.get(c.id) ?? 0
              return (
                <option key={c.id} value={c.id}>
                  {c.ordinal}. {plainChapterTitle(c.title)}{count > 0 ? ` (${count})` : ''}
                </option>
              )
            })}
          </select>
        </label>
        <label className="flex min-h-9 cursor-pointer items-center gap-2 text-sm">
          <input type="checkbox" className="size-4 accent-moss" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
          {t('editor.onlyIssues')}
        </label>
        {summary.data.volume.source_lang === 'ja' && (
          <label className="flex min-h-9 cursor-pointer items-center gap-2 text-sm">
            <input type="checkbox" className="size-4 accent-moss" checked={showRuby} onChange={(e) => setShowRuby(e.target.checked)} />
            {t('editor.showRuby')}
          </label>
        )}
      </EditorBar>
      <div className="mx-auto max-w-[1120px] animate-rise space-y-2 px-5 py-6 lg:px-12">
        {/* The bar shows the chapter in small type; screen readers still get a page heading. */}
        <h1 className="sr-only">{current?.title ? plainChapterTitle(current.title) : t('editor.title')}</h1>
        {segs.isPending && <Loading />}
        {segs.isError && <ErrorBox error={segs.error} />}
        <div className="grid grid-cols-2 gap-7 px-3 text-overline text-ink-muted">
          <span>
            {t('editor.sourceCol', {
              lang: t(`library.sourceLangs.${summary.data.volume.source_lang === 'ja' ? 'ja' : 'en'}`),
            })}
          </span>
          <span>{t('editor.targetCol')}</span>
        </div>
        <ul className="space-y-1">
          {rows.map((v) => (
            // Keyed on the segment only: a refetch after a job must not remount (and wipe) a
            // half-typed edit; the row itself follows the server text while it is not dirty.
            <SegmentRow
              key={v.segment.id}
              view={v}
              vid={vid}
              focused={search.segment === v.segment.id}
              edit={drafts.get(v.segment.id) ?? null}
              setDraft={setDraft}
              noteEdit={noteDrafts.get(v.segment.id) ?? null}
              setNoteDraft={setNoteDraft}
              notesOn={notesOn}
              showRuby={showRuby}
              lazy
            />
          ))}
        </ul>
        <ChapterPager vid={vid} prev={prevChapter} next={nextChapter} onMove={() => setSideIssueCursor(-1)} />
      </div>
    </>
  )
}

// Memoised for the side-by-side rows: every row gets the same stable setDraft and its own draft
// object, which stays the same object while another row is being typed in.
const SegmentRow = memo(function SegmentRow({
  view,
  vid,
  focused,
  edit,
  setDraft,
  noteEdit,
  setNoteDraft,
  onNext,
  notesOn,
  showRuby = true,
  lazy = false,
}: {
  view: SegmentView
  vid: number
  focused: boolean
  edit: Draft | null
  setDraft: SetDraft
  noteEdit: Draft | null
  setNoteDraft: SetDraft
  onNext?: () => void
  notesOn: boolean
  showRuby?: boolean
  lazy?: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const tr = view.translation
  const setEdit = (d: Draft | null) => setDraft(view.segment.id, d)
  const server = tr?.text ?? ''
  const text = edit?.text ?? server
  const setText = (value: string) => setEdit({ text: value, base: edit?.base ?? server })
  const [tags, setTags] = useState(false)
  const ref = useRef<HTMLTextAreaElement>(null)
  useEffect(() => {
    if (focused) ref.current?.focus()
  }, [focused])
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const save = useMutation({
    mutationFn: async ({ sent }: { sent: string; moveOn?: boolean }) =>
      unwrap(
        await (await api()).PUT('/api/v1/segments/{sid}', { params: { path: { sid: view.segment.id } }, body: { text: sent } }),
      ),
    onSuccess: (saved, { sent, moveOn }) => {
      const typed = ref.current?.value // undefined: the row was closed meanwhile
      setDraft(view.segment.id, afterSave(sent, saved.translation?.text ?? ''))
      // The saved line shows at once, not the old text until the refetch below is back.
      qc.setQueriesData<SegmentView[]>({ queryKey: ['volume', vid, 'segments'] }, (rows) =>
        rows?.map((r) => (r.segment.id === saved.segment.id ? saved : r)),
      )
      refresh()
      if (moveOn && typed === sent) onNext?.()
    },
  })
  const unlock = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).POST('/api/v1/segments/{sid}/unlock', { params: { path: { sid: view.segment.id } } })),
    onSuccess: refresh,
  })
  const dirty = edit !== null && edit.text !== server
  const changedMeanwhile = dirty && edit.base !== server // a job rewrote it while you typed
  const hasTags = view.segment.source_text.includes('<t')

  function onKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
      e.preventDefault()
      if (onNext) {
        // Reading view: moving on closes this row, and with it the error box. Move only once
        // the save went through, so a refused edit (a tag out of place) stays open and says why.
        if (dirty) save.mutate({ sent: text, moveOn: true })
        else onNext()
        return
      }
      if (dirty) save.mutate({ sent: text })
      const next = e.currentTarget.closest('li')?.nextElementSibling?.querySelector('textarea')
      next?.focus()
    }
  }

  return (
    <li
      id={`seg-${view.segment.id}`}
      className={`grid grid-cols-2 gap-7 rounded-xl px-3 py-4 transition-colors duration-150 ${dirty ? 'bg-paper-raised ring-1 ring-amber' : 'hover:bg-paper-sunk/60'} ${lazy && !dirty && !focused ? LAZY_ROW : ''}`}
    >
      <div className="min-w-0 space-y-2">
        <p className="text-reading-en whitespace-pre-wrap text-ink-muted">
          {showRuby ? view.segment.plain_text : plainChapterTitle(view.segment.plain_text)}
        </p>
        {/* The save is checked against these tags (422 otherwise), so they stay one click away. */}
        {hasTags && (
          <>
            <div className="flex flex-wrap items-center gap-2">
              <Button variant="quiet" size="sm" className="-ml-3.5" aria-expanded={tags} onClick={() => setTags(!tags)}>
                {tags ? t('editor.hideTags') : t('editor.showTags')}
              </Button>
              <span className="text-xs text-ink-muted">{t('editor.keepTagsHint')}</span>
            </div>
            {tags && <code className="block text-xs break-words whitespace-pre-wrap text-ink-muted">{view.segment.source_text}</code>}
          </>
        )}
      </div>
      <div className="min-w-0 space-y-2">
        <textarea
          ref={ref}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          rows={estimateRows(text)}
          placeholder={t('editor.untranslated')}
          aria-label={`${t('editor.target')} ${view.segment.ordinal}`}
          className={`${EDIT_BOX} ${dirty ? 'border-amber bg-paper-raised' : 'border-transparent bg-transparent hover:border-line focus:border-moss focus:bg-paper-raised'}`}
        />
        <div className="flex flex-wrap items-center gap-2 text-xs">
          {tr?.human_locked && (
            <StatusChip tone="done">
              {/* Pops in when a save locks the line (§5.4): the chip mounts at that moment. */}
              <LockIcon className="size-3.5 animate-lock" />
              {t('editor.locked')}
            </StatusChip>
          )}
          {tr && <StatusChip tone="idle">{originLabel(tr.model, tr.origin, t)}</StatusChip>}
          {view.issues.map((i) => (
            <StatusChip key={i.id} tone={i.severity === 'error' ? 'error' : 'running'}>
              <span title={issueText(i.message, t)}>{issueLabel(i.code, t)}</span>
            </StatusChip>
          ))}
          {changedMeanwhile && <StatusChip tone="running">{t('editor.changedMeanwhile')}</StatusChip>}
          <span className="flex-1" />
          {dirty && (
            <Button variant="ghost" size="sm" onClick={() => setEdit(null)}>
              {t('editor.discard')}
            </Button>
          )}
          {dirty && (
            <Button size="sm" onClick={() => save.mutate({ sent: text })} disabled={save.isPending} pending={save.isPending}>
              {t('editor.save')}
            </Button>
          )}
          {tr?.human_locked && !dirty && (
            <Button variant="quiet" size="sm" onClick={() => unlock.mutate()}>
              {t('editor.unlock')}
            </Button>
          )}
        </div>
        {dirty && <p className="text-xs text-ink-muted">{t('editor.saveHint')}</p>}
        {view.issues.length > 0 && (
          <ul className="space-y-0.5 text-xs text-ink-muted">
            {view.issues.map((i) => (
              <li key={i.id}>• {issueText(i.message, t)}</li>
            ))}
          </ul>
        )}
        {save.isError && <ErrorBox error={save.error} />}
        {tr && (
          <TranslatorNote
            sid={view.segment.id}
            vid={vid}
            note={view.translator_note ?? null}
            edit={noteEdit}
            setDraft={setNoteDraft}
            notesOn={notesOn}
          />
        )}
        {tr && <Layers sid={view.segment.id} vid={vid} current={tr.text} />}
      </div>
    </li>
  )
})

// The line's translator's note (ADR-0019): shown, edited or deleted here. Saving a note does
// not lock the line; it only changes the note.
function TranslatorNote({
  sid,
  vid,
  note,
  edit,
  setDraft,
  notesOn,
}: {
  sid: number
  vid: number
  note: string | null
  edit: Draft | null // null: not editing
  setDraft: SetDraft
  notesOn: boolean
}) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const text = edit?.text ?? null
  const setText = (value: string) => setDraft(sid, { text: value, base: edit?.base ?? note ?? '' })
  const discard = () => {
    setDraft(sid, null)
    save.reset()
    remove.reset()
  }
  const refresh = () => void qc.invalidateQueries({ queryKey: ['volume', vid] })
  const save = useMutation({
    mutationFn: async (value: string) =>
      unwrap(await (await api()).PUT('/api/v1/segments/{sid}/note', { params: { path: { sid } }, body: { text: value } })),
    onSuccess: (_saved, sent) => {
      setDraft(sid, afterSave(sent, sent))
      refresh()
    },
  })
  const remove = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).DELETE('/api/v1/segments/{sid}/note', { params: { path: { sid } } })),
    onSuccess: refresh,
  })
  const error = save.isError ? save.error : remove.isError ? remove.error : null
  if (text !== null) {
    return (
      <div className="space-y-2 text-xs">
        <textarea
          value={text}
          onChange={(e) => setText(e.target.value)}
          rows={2}
          aria-label={t('editor.note')}
          className={TEXTAREA}
        />
        <p className="text-ink-muted">{t('editor.noteHint')}</p>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" onClick={() => save.mutate(text)} disabled={save.isPending} pending={save.isPending}>
            {t('editor.noteSave')}
          </Button>
          <Button variant="ghost" size="sm" onClick={discard}>
            {t('editor.discard')}
          </Button>
        </div>
        {error !== null && <ErrorBox error={error} />}
      </div>
    )
  }
  if (note === null) {
    // Adding one only makes sense while the series prints notes.
    return notesOn ? (
      <Button variant="quiet" size="sm" className="-ml-3.5" onClick={() => setText('')}>
        {t('editor.noteAdd')}
      </Button>
    ) : null
  }
  return (
    <div className="space-y-1 rounded-[10px] border border-line bg-paper p-3 text-xs">
      <p className="font-medium text-ink-muted">{t('editor.note')}</p>
      <p className="whitespace-pre-wrap">{note}</p>
      {!notesOn && <p className="text-ink-muted">{t('editor.noteOff')}</p>}
      <div className="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" onClick={() => setText(note)}>
          {t('editor.noteEdit')}
        </Button>
        <Button variant="quiet" size="sm" onClick={() => remove.mutate()} disabled={remove.isPending} pending={remove.isPending}>
          {t('editor.noteDelete')}
        </Button>
      </div>
      {error !== null && <ErrorBox error={error} />}
    </div>
  )
}

// Review Desk layers: Source (left column) / Draft = the first valid machine text / Final = what
// is stored now. Fetched on open only; every attempt can be restored (a restore locks the line).
function Layers({ sid, vid, current }: { sid: number; vid: number; current: string }) {
  const { t, i18n } = useTranslation()
  const qc = useQueryClient()
  const [open, setOpen] = useState(false)
  const attempts = useQuery({
    enabled: open,
    queryKey: ['segment', sid, 'attempts'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/segments/{sid}/attempts', { params: { path: { sid } } })),
  })
  const restore = useMutation({
    mutationFn: async (aid: number) =>
      unwrap(
        await (await api()).POST('/api/v1/segments/{sid}/attempts/{aid}/restore', {
          params: { path: { sid, aid } },
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['volume', vid] })
      void qc.invalidateQueries({ queryKey: ['segment', sid, 'attempts'] })
    },
  })
  const list = attempts.data ?? []
  const draft = list.length ? list[list.length - 1] : undefined // newest first: the last is the draft
  return (
    <details className="text-xs" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer py-1 text-ink-muted hover:text-ink">{t('editor.layers')}</summary>
      {attempts.isPending && open && <Loading />}
      {attempts.isError && <ErrorBox error={attempts.error} />}
      {attempts.data && (
        <div className="mt-2 space-y-2 rounded-[10px] border border-line bg-paper p-3">
          <dl className="grid grid-cols-[6rem_1fr] gap-x-2 gap-y-1">
            <dt className="font-medium text-ink-muted">{t('editor.draft')}</dt>
            <dd className="whitespace-pre-wrap">{draft ? draft.text : '—'}</dd>
            <dt className="font-medium text-ink-muted">{t('editor.final')}</dt>
            <dd className="whitespace-pre-wrap">{current}</dd>
          </dl>
          {list.length > 1 && (
            <ol className="space-y-1 border-t border-line pt-2">
              {list.map((a) => (
                <li key={a.id} className="flex items-start gap-2">
                  <span className="shrink-0 text-ink-muted">
                    {/* Stored in UTC: shown in the reader's own time zone and date format. */}
                    {new Date(a.created_at).toLocaleString(i18n.language, { dateStyle: 'short', timeStyle: 'short' })} ·{' '}
                    {originLabel(a.model, a.origin, t)}
                  </span>
                  <span className="flex-1 whitespace-pre-wrap">{a.text}</span>
                  {a.text !== current && (
                    <Button variant="ghost" size="sm" onClick={() => restore.mutate(a.id)} disabled={restore.isPending}>
                      {t('editor.restore')}
                    </Button>
                  )}
                </li>
              ))}
            </ol>
          )}
          {restore.isError && <ErrorBox error={restore.error} />}
        </div>
      )}
    </details>
  )
}
