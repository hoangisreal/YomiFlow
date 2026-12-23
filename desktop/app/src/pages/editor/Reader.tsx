import { useNavigate } from '@tanstack/react-router'
import { memo, useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, ErrorBox, Loading } from '../../components/ui'
import { stripTags } from '../../lib/text/text'
import { plainChapterTitle } from '../../lib/jobs/volume'
import { ChapterPager } from './ChapterPager'
import { type Chapter, EditorBar, ModeSwitch, type VolumeRow } from './EditorBar'
import { SegmentRow } from './SegmentRow'
import { TypoPanel } from './TypoPanel'
import { type Draft, type Drafts, isUnsaved, type SegmentView, type SetDraft } from './drafts'
import { findNextIssueChapter } from './nextIssue'
import { LAZY_ROW } from './style'
import { loadTypo, type Typo, TYPO_KEY } from './typo'

export function Reader({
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
