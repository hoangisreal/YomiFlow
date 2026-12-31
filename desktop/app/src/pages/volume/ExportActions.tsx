import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { ExportStylePanel } from '../../components/ExportStylePanel'
import { Button, ErrorBox, INPUT, StatusChip } from '../../components/ui'
import { loadCover } from '../../lib/ui/cover'
import { useConfirm } from '../../lib/ui/confirm'
import { getExportStyle, NEUTRAL_STYLE, runStyledExport, type ExportStyle } from '../../lib/ui/features'
import { useJob, useVolumeJob } from '../../lib/jobs/jobs'
import { useStartJob } from '../../lib/jobs/volume'
import { jobMessage } from '../../lib/jobs/outcome'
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
  const [captions, setCaptions] = useState<Record<string, string>>({})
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
        captions: Object.fromEntries(Object.entries(captions).filter(([, text]) => text.trim())),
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
      <Illustrations vid={vid} captions={captions} onChange={(id, text) => setCaptions(prev => ({ ...prev, [id]: text }))} />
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

function Illustrations({ vid, captions, onChange }: {
  vid: number
  captions: Record<string, string>
  onChange: (id: string, text: string) => void
}) {
  const { t } = useTranslation()
  const [open, setOpen] = useState(false)
  const [selected, setSelected] = useState('')
  const images = useQuery({
    queryKey: ['illustrations', vid],
    enabled: open,
    staleTime: Infinity,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/volumes/{vid}/illustrations', {
      params: { path: { vid } },
    })),
  })
  const id = selected || images.data?.[0]
  const start = useStartJob(vid)
  const busy = useVolumeJob(vid)
  const [asked, setAsked] = useState<{ vid: number; image: string; job: number; base: string }>()
  const job = useJob(asked?.job)
  const result = job?.outcome_data?.preview
  const [preview, setPreview] = useState<{ id: string; url: string | null }>()
  useEffect(() => {
    if (!open || !id) return
    let gone = false
    let objectUrl: string | null = null
    void loadCover(`/api/v1/volumes/${vid}/illustrations/${id}`, 900).then(url => {
      if (gone) {
        if (url) URL.revokeObjectURL(url)
        return
      }
      objectUrl = url
      setPreview({ id, url })
    }, () => { if (!gone) setPreview({ id, url: null }) })
    return () => {
      gone = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [id, open, vid])
  return (
    <details className="max-w-md space-y-2" onToggle={e => setOpen(e.currentTarget.open)}>
      <summary className="cursor-pointer font-medium">{t('volume.captions')}</summary>
      <p className="text-xs text-ink-muted">{t('volume.captionsHint')}</p>
      {images.isError && <ErrorBox error={images.error} />}
      {images.data?.length === 0 && <p>{t('volume.noPictures')}</p>}
      {id && (
        <>
          <select className={INPUT} aria-label={t('volume.captions')} value={id} onChange={e => setSelected(e.target.value)}>
            {images.data?.map((key, index) => (
              <option key={key} value={key}>{t('volume.picture', { number: index + 1 })}{captions[key]?.trim() ? ' ✓' : ''}</option>
            ))}
          </select>
          {open && preview?.id === id && (preview.url
            ? <img className="max-h-96 max-w-full object-contain" alt={t('volume.captions')} src={preview.url} />
            : <p>{t('volume.noPictures')}</p>)}
          <Button size="sm" variant="quiet" disabled={!!busy || start.isPending || preview?.id !== id || !preview.url} onClick={() => {
            void start.mutateAsync({ kind: 'caption', request: id, ask: t('volume.askImage') }).then(row => {
              if (row && !row.already_running) setAsked({ vid, image: id, job: row.job_id, base: captions[id] ?? '' })
            }, () => { /* shown below */ })
          }}>{t('volume.translateImage')}</Button>
          {start.isError && <ErrorBox error={start.error} />}
          {asked?.vid === vid && asked.image === id && job && (job.status === 'failed' || job.status === 'cancelled') && (
            <p role="status" className="text-rust">{jobMessage(job, t)}</p>
          )}
          {asked?.vid === vid && asked.image === id && typeof result === 'string' && (
            <div className="whitespace-pre-wrap rounded-lg bg-paper-sunk p-3">
              <p>{result}</p>
              {asked.base !== (captions[id] ?? '') ? <p>{t('editor.changedMeanwhile')}</p> :
                <Button size="sm" onClick={() => { onChange(id, result); setAsked(undefined) }}>{t('editor.redoUse')}</Button>}
            </div>
          )}
          <label className="block">{t('volume.caption')}
            <textarea className={INPUT} value={captions[id] ?? ''} maxLength={1200} onChange={e => onChange(id, e.target.value)} />
          </label>
        </>
      )}
    </details>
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
