// Translation view. "Đọc" reads the chapter as a book with
// flagged lines marked; clicking a paragraph opens the same edit row as "Song song", the
// bilingual EN | VI rows. Hand edits lock the line (human_locked) so no machine run overwrites
// it. Ctrl+Enter saves and moves on. Reading comes first: Vietnamese in the serif at reading
// size, English muted beside it, quiet chrome.
import { useQuery } from '@tanstack/react-query'
import { useBlocker, useNavigate, useSearch } from '@tanstack/react-router'
import { useEffect, useRef, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, ErrorBox, Loading, SELECT_SM } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { plainChapterTitle, useVid } from '../../lib/jobs/volume'
import { ChapterPager } from './ChapterPager'
import { EditorBar, type Mode, ModeSwitch } from './EditorBar'
import { Reader } from './Reader'
import { SegmentRow } from './SegmentRow'
import { isUnsaved, useDrafts } from './drafts'
import { findNextIssueChapter } from './nextIssue'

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
