import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { ExportStylePanel } from '../../components/ExportStylePanel'
import { Button, ErrorBox, INPUT, StatusChip } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { getExportStyle, NEUTRAL_STYLE, runStyledExport, type ExportStyle } from '../../lib/ui/features'
import { written } from '../../lib/jobs/finished'
import { saveExport } from '../../lib/desktop/download'
import { inDesktop } from '../../lib/desktop/desktop'
import type { Summary } from './plan'

export function ExportActions({ s, primary = false }: { s: Summary; primary?: boolean }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const qc = useQueryClient()
  const vid = s.volume.id
  const exported = useQuery({
    queryKey: ['volume', vid, 'export'],
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/volumes/{vid}/export', { params: { path: { vid } } })),
  })
  // The Vietnamese title goes into the book's metadata (dc:title); empty keeps the original.
  const [title, setTitle] = useState('')
  // Off by default: the bilingual book is for checking or learning, the plain one for reading.
  const [bilingual, setBilingual] = useState(false)
  const savedStyle = useQuery({
    queryKey: ['export-style'],
    queryFn: getExportStyle,
  })
  const [styleDraft, setStyleDraft] = useState<ExportStyle | null>(null)
  const effectiveStyle = styleDraft ?? savedStyle.data ?? NEUTRAL_STYLE
  const doExport = useMutation({
    mutationFn: async (allowStale: boolean) =>
      runStyledExport(vid, {
        allow_stale: allowStale,
        title: title.trim() || null,
        bilingual,
        style: effectiveStyle,
      }),
    onSuccess: () => {
      save.reset() // the saved copy is of the previous export now
      void qc.invalidateQueries({ queryKey: ['volume', vid, 'export'] })
      void qc.invalidateQueries({ queryKey: ['volumes'] }) // the shelf chip says "exported"
    },
  })
  // Keyed by its volume: the router reuses this page across $vid, so an old "saved to" line
  // must not show on another volume (nor after a newer export, which resets it).
  const save = useMutation({
    // The name is for a browser download; the desktop shell saves the sidecar's own file name.
    mutationFn: (forVid: number) => saveExport(forVid, (exported.data?.report?.output ?? '').split(/[\\/]/).pop() || 'book.epub'),
  })
  const savedPath = save.variables === vid ? save.data : null
  const fileWarnings = exported.data?.report?.validation_warnings ?? []
  const sourceFaults = exported.data?.report?.source_faults ?? 0
  const stale = s.stale ?? 0
  // Stale text (a failed re-translation kept the old version) is shipped only once confirmed;
  // the sidecar refuses it otherwise (409), so a count that changed meanwhile still stops here.
  const missing = s.segments - written(s)
  const exportBook = async () => {
    // An unfinished book exports with English left in it: say how much before writing it.
    if (missing > 0 && !(await confirm(t('volume.exportUnfinishedAsk', { count: missing })))) return
    if (stale && !(await confirm(t('volume.staleConfirm', { count: stale })))) return
    doExport.mutate(stale > 0)
  }
  const openFolder = useMutation({
    mutationFn: async () => {
      const r = await (await api()).POST('/api/v1/open-downloads')
      if (!r.response.ok) unwrap(r)
    },
  })
  return (
    <div className="space-y-3 text-sm">
      <label className="block max-w-md">
        <span className="font-medium">{t('volume.exportTitle')}</span>
        <input
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={s.volume.title}
          maxLength={300}
          className={`mt-1 ${INPUT}`}
        />
        <span className="mt-1 block text-xs text-ink-muted">{t('volume.exportTitleHint')}</span>
      </label>
      <label className="flex max-w-md cursor-pointer items-start gap-3">
        <input
          type="checkbox"
          className="mt-0.5 size-4 accent-moss"
          checked={bilingual}
          onChange={(e) => setBilingual(e.target.checked)}
        />
        <span>
          <span className="font-medium">{t('volume.exportBilingual')}</span>
          <span className="block text-xs text-ink-muted">{t('volume.exportBilingualHint')}</span>
          {exported.data && (
            <span className="mt-1 block font-mono text-xs text-ink-muted">
              {t('volume.exportFilePreview', { name: bilingual ? exported.data.file_name_bilingual : exported.data.file_name })}
            </span>
          )}
        </span>
      </label>
      <ExportStylePanel value={effectiveStyle} onChange={setStyleDraft} />
      <div className="flex flex-wrap items-center gap-2">
        <Button
          variant={primary ? 'primary' : 'ghost'}
          onClick={() => void exportBook()}
          disabled={doExport.isPending}
          pending={doExport.isPending}
        >
          {doExport.isPending ? t('volume.exporting') : t('volume.export')}
        </Button>
        {exported.data?.downloadable && (
          <Button variant="ghost" disabled={save.isPending} onClick={() => save.mutate(vid)}>
            {t('volume.download')}
          </Button>
        )}
      </div>
      {exported.data?.report && (
        <ExportReportView
          applied={exported.data.report.applied}
          check={exported.data.report.epubcheck ?? null}
          ran={exported.data.report.epubcheck_ran ?? true}
        />
      )}
      {(exported.data?.report?.style?.warnings ?? []).map((w, i) => (
        <p key={i} className="text-amber">
          {w}
        </p>
      ))}
      {exported.data?.report?.bilingual && (
        <p className="text-ink-muted">{t('volume.exportedBilingual', { count: exported.data.report.bilingual_pairs ?? 0 })}</p>
      )}
      {(exported.data?.report?.untranslated ?? 0) > 0 && (
        <p className="text-amber">{t('volume.exportUntranslated', { count: exported.data?.report?.untranslated })}</p>
      )}
      {(exported.data?.report?.failed ?? []).length > 0 && (
        <p className="text-amber">{t('volume.exportFailed', { count: exported.data?.report?.failed?.length })}</p>
      )}
      {fileWarnings.length > sourceFaults && (
        <div className="text-amber">
          {t('volume.exportFileWarnings')}
          <Details label={t('volume.exportFileDetails')} text={fileWarnings.slice(sourceFaults).join('\n')} />
        </div>
      )}
      {sourceFaults > 0 && (
        <div className="text-ink-muted">
          {t('volume.exportSourceFaults')}
          <Details label={t('volume.exportFileDetails')} text={fileWarnings.slice(0, sourceFaults).join('\n')} />
        </div>
      )}
      {(exported.data?.report?.long_untranslated ?? 0) > 0 && (
        <p className="text-amber">
          {t('volume.exportLong', { count: exported.data?.report?.long_untranslated, vid })}
        </p>
      )}
      {(exported.data?.report?.mismatched ?? 0) > 0 && (
        <p className="text-amber">
          {t('volume.exportMismatched', { count: exported.data?.report?.mismatched, vid })}
        </p>
      )}
      {(exported.data?.report?.long_translated ?? 0) > 0 &&
        ((exported.data?.report?.long_untranslated ?? 0) > 0 || (exported.data?.report?.mismatched ?? 0) > 0) && (
          <p className="text-amber">
            {t('volume.exportLongPaid', { count: exported.data?.report?.long_translated })}
          </p>
        )}
      {(exported.data?.report?.dry_run ?? 0) > 0 && (
        <p className="text-amber">{t('volume.exportDryRun', { count: exported.data?.report?.dry_run })}</p>
      )}
      {stale > 0 && <p className="text-amber">{t('volume.stale', { count: stale })}</p>}
      {savedPath && (
        <p role="status" className="flex flex-wrap items-center gap-2 text-moss">
          {t('volume.savedTo', { path: savedPath })}
          {inDesktop() && (
            <Button size="sm" variant="ghost" disabled={openFolder.isPending} onClick={() => openFolder.mutate()}>
              {t('volume.openFolder')}
            </Button>
          )}
        </p>
      )}
      {openFolder.isError && <ErrorBox error={openFolder.error} />}
      {doExport.isError && <ErrorBox error={doExport.error} />}
      {save.isError && save.variables === vid && <ErrorBox error={save.error} />}
    </div>
  )
}

function ExportReportView({ applied, check, ran }: { applied: number; check: string | null; ran: boolean }) {
  const { t } = useTranslation()
  if (!check) {
    return <p className="text-ink-muted">{t('volume.exported', { applied, check: '—' })}</p>
  }
  const ok = check.trim().toUpperCase() === 'OK'
  return (
    <div className="space-y-1.5 text-ink-muted">
      <div className="flex flex-wrap items-center gap-2">
        <span>{t('volume.exportedShort', { applied })}</span>
        <StatusChip tone={ok ? 'done' : ran ? 'running' : 'idle'}>
          {t('volume.epubcheckLabel')}: {t(ok ? 'volume.epubcheckOk' : ran ? 'volume.epubcheckIssues' : 'volume.epubcheckNotRun')}
        </StatusChip>
      </div>
      {!ok && <Details label={t('volume.epubcheckDetails')} text={check} />}
    </div>
  )
}

function Details({ label, text }: { label: string; text: string }) {
  return (
    <details className="text-xs">
      <summary className="cursor-pointer font-medium text-ink-muted hover:text-ink">{label}</summary>
      <pre className="mt-1.5 max-h-48 overflow-auto rounded-lg border border-line bg-paper p-2.5 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-all text-ink-muted">
        {text}
      </pre>
    </details>
  )
}
