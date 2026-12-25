import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { ResetDialog } from '../../components/ResetDialog'
import { Button, Panel, Progress, StatusChip } from '../../components/ui'
import { percent } from '../../lib/text/format'
import { plainChapterTitle } from '../../lib/jobs/volume'
import type { Summary } from './plan'

const TOC_SHOWN = 12
const ROW = '-mx-2 flex min-h-11 items-center gap-3 rounded-lg px-2 text-sm transition-colors duration-150 hover:bg-paper-sunk'

/** "Mục lục" (§5.2.5): one 44px row per chapter with its own progress; click opens the editor.
 * Choosing chapters to reset turns the rows into checkboxes. */
export function Contents({ s, busy }: { s: Summary; busy: boolean }) {
  const { t } = useTranslation()
  const [all, setAll] = useState(false)
  const [picked, setPicked] = useState<ReadonlySet<number> | null>(null) // null: not choosing
  const [asking, setAsking] = useState<number[] | null>(null) // the chapters the open dialog is about
  // Counted by the server (summary.chapter_progress): the page loads no list of lines.
  const counts = new Map(
    s.chapter_progress.map((p) => [p.chapter_id, { total: p.segments, done: p.translated, issues: p.open_issues ?? 0 }]),
  )
  const choosing = picked !== null && !busy
  const shown = all || choosing ? s.chapters : s.chapters.slice(0, TOC_SHOWN)
  const toggle = (id: number) => {
    const next = new Set(picked)
    if (!next.delete(id)) next.add(id)
    setPicked(next)
  }
  return (
    <Panel title={t('volume.chapters')}>
      <ol>
        {shown.map((c) => {
          const n = counts.get(c.id)
          const pct = n ? percent(n.done, n.total) : 0
          const state = !n ? null : pct >= 100 ? 'done' : pct > 0 ? 'partial' : 'none'
          const row = (
            <>
              <span className="w-6 shrink-0 text-ink-muted tabular-nums">{String(c.ordinal).padStart(2, '0')}</span>
              <span className="min-w-0 flex-1 truncate">{plainChapterTitle(c.title) || `#${c.ordinal}`}</span>
              {n && n.issues > 0 && <StatusChip tone="running">{n.issues}</StatusChip>}
              {state && (
                <>
                  <Progress value={pct} className="w-24 shrink-0 max-sm:hidden" label={`${pct}%`} />
                  <span className={`w-20 shrink-0 text-right text-xs ${state === 'done' ? 'text-moss' : 'text-ink-muted'}`}>
                    {t(`volume.chapterState.${state}`)}
                  </span>
                </>
              )}
            </>
          )
          return (
            <li key={c.id}>
              {choosing ? (
                <label className={`${ROW} cursor-pointer`}>
                  <input
                    type="checkbox"
                    className="size-4 shrink-0 accent-moss"
                    checked={picked.has(c.id)}
                    onChange={() => toggle(c.id)}
                  />
                  {row}
                </label>
              ) : (
                <Link to="/v/$vid/editor" params={{ vid: String(s.volume.id) }} search={{ chapter: c.id }} className={ROW}>
                  {row}
                </Link>
              )}
            </li>
          )
        })}
      </ol>
      <div className="mt-2 -ml-3.5 flex flex-wrap items-center gap-2">
        {s.chapters.length > TOC_SHOWN && !all && !choosing && (
          <Button variant="quiet" size="sm" onClick={() => setAll(true)}>
            {t('volume.allChapters', { count: s.chapters.length })}
          </Button>
        )}
        {s.translated + s.dry_run > 0 && !busy && !choosing && (
          <Button variant="quiet" size="sm" onClick={() => setPicked(new Set())}>
            {t('reset.choose')}
          </Button>
        )}
        {choosing && (
          <>
            <Button size="sm" className="ml-3.5" disabled={picked.size === 0} onClick={() => setAsking([...picked])}>
              {t('reset.doChapters', { n: picked.size })}
            </Button>
            <Button variant="quiet" size="sm" onClick={() => setPicked(null)}>
              {t('common.cancel')}
            </Button>
          </>
        )}
      </div>
      {asking && (
        <ResetDialog
          title={t('reset.titleChapters', { n: asking.length })}
          volumes={[s.volume.id]}
          chapters={asking}
          onClose={() => setAsking(null)}
          onDone={() => setPicked(null)}
        />
      )}
    </Panel>
  )
}
