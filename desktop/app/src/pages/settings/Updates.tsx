import { useMutation, useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { Button, Card, Progress } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { checkUpdate, getUpdateStatus, installUpdate, onUpdateProgress, type UpdateProgress } from '../../lib/desktop/desktop'
import { percent } from '../../lib/text/format'
import { ACTIVE, useJobs } from '../../lib/jobs/jobs'
import { dismissUpdate, formatMegabytes, formatReleaseDate, isStaleOffer, parseUpdateError, recordManualUpdateCheck, releaseUrl, setAutoCheckUpdate, updateView, useUpdateState } from '../../lib/desktop/update'
import { OutLink } from './Connections'

export function Updates() {
  const { t, i18n } = useTranslation()
  const confirm = useConfirm()
  const { jobs } = useJobs()
  const updateState = useUpdateState()
  const [progress, setProgress] = useState<UpdateProgress | null>(null)
  const runningCount = Object.values(jobs).filter((e) => ACTIVE.has(e.job.status)).length

  const status = useQuery({
    queryKey: ['update-status'],
    queryFn: getUpdateStatus,
  })
  const check = useMutation({
    mutationFn: checkUpdate,
    onSuccess: (info) => {
      if (info) recordManualUpdateCheck(info)
    },
  })
  const install = useMutation({
    mutationFn: async () => {
      setProgress({ stage: 'downloading', downloaded: 0, total: null })
      try {
        await installUpdate()
      } finally {
        setProgress(null)
      }
    },
  })

  const onCheck = () => {
    install.reset()
    check.mutate()
  }

  const onInstall = async (version: string) => {
    const ask =
      runningCount > 0
        ? t('update.confirmRunning', { version, count: runningCount })
        : t('update.confirm', { version })
    // Ask first before flipping install.isPending: nothing downloads in the background.
    if (!(await confirm(ask))) return
    check.reset()
    install.mutate()
  }

  useEffect(() => {
    let active = true
    let unlisten: (() => void) | null = null
    void onUpdateProgress((p) => {
      if (active) setProgress(p)
    })
      .then((fn) => {
        if (active) unlisten = fn
        else fn()
      })
      .catch(() => {
        /* ignore if event bridge is unavailable */
      })
    return () => {
      active = false
      unlisten?.()
    }
  }, [])

  // Drop cached offer if the installed version already matches or passed it.
  const cachedOffer =
    updateState.available && status.data && isStaleOffer(updateState.available, status.data.current)
      ? null
      : updateState.available
  const info = check.data ?? cachedOffer
  const currentVersion = info?.current ?? status.data?.current ?? null
  const view = info ? updateView(info) : null
  const releaseDate = formatReleaseDate(info?.date, i18n.language === 'vi' ? 'vi-VN' : 'en-US')
  const isDismissed = Boolean(info?.version && updateState.dismissed === info.version)
  const progressPct =
    progress?.stage === 'installing'
      ? 100
      : progress?.total && progress.total > 0
        ? percent(progress.downloaded, progress.total)
        : undefined
  const progressStageText = !progress
    ? null
    : progress.stage === 'installing'
      ? t('update.installing')
      : t('update.downloading')
  const progressDetailText = !progress || progress.stage === 'installing'
    ? null
    : progress.total && progress.total > 0
      ? t('update.downloadingPct', {
          pct: progressPct ?? 0,
          done: formatMegabytes(progress.downloaded),
          total: formatMegabytes(progress.total),
        })
      : t('update.downloadingSize', { done: formatMegabytes(progress.downloaded) })

  const renderError = (err: unknown, key: number) => {
    const parsed = parseUpdateError(err)
    const msg = t(`update.errors.${parsed.code}`, { error: parsed.detail })
    return (
      <p key={key} role="alert" className="text-rust">
        {msg}
      </p>
    )
  }

  return (
    <Card title={t('update.title')}>
      <div className="space-y-3 text-sm">
        {currentVersion && <p>{t('update.current', { version: currentVersion })}</p>}
        {info?.version && (
          <div className="space-y-1">
            <p className="font-medium">{t('update.available', { version: info.version })}</p>
            {releaseDate && <p className="text-xs text-ink-muted">{t('update.releasedOn', { date: releaseDate })}</p>}
            {info.notes?.trim() && (
              <details className="pt-1">
                <summary className="cursor-pointer text-xs font-medium text-ink-muted hover:text-ink">
                  {t('update.notes')}
                </summary>
                <pre className="mt-2 max-h-60 overflow-y-auto whitespace-pre-wrap break-words rounded-[10px] border border-line bg-paper p-3 font-sans text-xs leading-relaxed text-ink-muted">
                  {info.notes.trim()}
                </pre>
              </details>
            )}
          </div>
        )}
        {view?.note && <p>{t(`update.${view.note}`)}</p>}
        {info?.version && view?.install && runningCount > 0 && !install.isPending && (
          <p className="text-amber">{t('update.runningWarning', { count: runningCount })}</p>
        )}
        {view?.link && (
          <p>
            <OutLink href={releaseUrl(info?.version)}>
              {info?.version ? t('update.releasesTag', { version: info.version.replace(/^v/, '') }) : t('update.releases')}
            </OutLink>
          </p>
        )}
        {install.isPending && progress && (
          <div className="space-y-1.5">
            <Progress value={progressPct} tone="running" thick label={progressStageText ?? t('update.downloading')} />
            <p role="status" aria-live="polite" className="text-xs font-medium text-ink-muted">
              {progressStageText}
            </p>
            {progressDetailText && <p className="text-xs text-ink-muted tabular-nums">{progressDetailText}</p>}
          </div>
        )}
        {/* Not ErrorBox: it adds its own "Error:" prefix to what update.errors.* already says. */}
        {[check.error, install.error].map((err, i) => err && renderError(err, i))}
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" onClick={onCheck} disabled={check.isPending || install.isPending}>
            {check.isPending ? t('update.checking') : t('update.check')}
          </Button>
          {info?.version && view?.install && (
            <Button onClick={() => void onInstall(info.version ?? '')} disabled={install.isPending} pending={install.isPending}>
              {t('update.install')}
            </Button>
          )}
          {info?.version && !isDismissed && (
            <Button variant="quiet" onClick={() => dismissUpdate(info.version)} disabled={install.isPending}>
              {t('update.skip')}
            </Button>
          )}
        </div>
        {isDismissed && info?.version && (
          <p className="flex flex-wrap items-center gap-2 text-xs text-ink-muted">
            <span>{t('update.skipped', { version: info.version })}</span>
            <button type="button" className="underline hover:text-ink" onClick={() => dismissUpdate(null)}>
              {t('update.showReminder')}
            </button>
          </p>
        )}
        <label className="flex cursor-pointer items-start gap-3 border-t border-line pt-3">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={updateState.autoCheck}
            onChange={(e) => setAutoCheckUpdate(e.target.checked)}
          />
          <span>
            <span className="font-medium">{t('update.autoCheck')}</span>
            <span className="block text-ink-muted">{t('update.autoCheckHint')}</span>
          </span>
        </label>
      </div>
    </Card>
  )
}
