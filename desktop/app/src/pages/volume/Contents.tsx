import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Panel, Progress, StatusChip } from '../../components/ui'
import { percent } from '../../lib/text/format'
import { plainChapterTitle } from '../../lib/jobs/volume'
import type { Summary } from './plan'

const TOC_SHOWN = 12

/** "Mục lục" (§5.2.5): one 44px row per chapter with its own progress; click opens the editor. */
export function Contents({ s }: { s: Summary }) {
  const { t } = useTranslation()
  const [all, setAll] = useState(false)
  // Counted by the server (summary.chapter_progress): the page loads no list of lines.
  const counts = new Map(
    s.chapter_progress.map((p) => [p.chapter_id, { total: p.segments, done: p.translated, issues: p.open_issues ?? 0 }]),
  )
  const shown = all ? s.chapters : s.chapters.slice(0, TOC_SHOWN)
  return (
    <Panel title={t('volume.chapters')}>
      <ol>
        {shown.map((c) => {
          const n = counts.get(c.id)
          const pct = n ? percent(n.done, n.total) : 0
          const state = !n ? null : pct >= 100 ? 'done' : pct > 0 ? 'partial' : 'none'
          return (
            <li key={c.id}>
              <Link
                to="/v/$vid/editor"
                params={{ vid: String(s.volume.id) }}
                search={{ chapter: c.id }}
                className="-mx-2 flex min-h-11 items-center gap-3 rounded-lg px-2 text-sm transition-colors duration-150 hover:bg-paper-sunk"
              >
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
              </Link>
            </li>
          )
        })}
      </ol>
      {s.chapters.length > TOC_SHOWN && !all && (
        <Button variant="quiet" size="sm" className="mt-2 -ml-3.5" onClick={() => setAll(true)}>
          {t('volume.allChapters', { count: s.chapters.length })}
        </Button>
      )}
    </Panel>
  )
}
