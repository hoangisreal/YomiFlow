// Settings: appearance, where keys are kept, the AI connections, then what each step
// translates with (a saved key can be applied to every step from its connection row).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { Badge, BOX, Button, Card, ErrorBox, Loading, Page, Progress, Segmented } from '../components/ui'
import { LANGS, setLang, type Lang } from '../i18n'
import { parseBudget, useConfirm } from '../lib/confirm'
import { checkUpdate, getUpdateStatus, inDesktop, installUpdate, onUpdateProgress, type UpdateProgress } from '../lib/desktop'
import { percent } from '../lib/format'
import { ACTIVE, useJobs } from '../lib/jobs'
import {
  badgeVersion,
  dismissUpdate,
  formatMegabytes,
  formatReleaseDate,
  isStaleOffer,
  parseUpdateError,
  recordManualUpdateCheck,
  releaseUrl,
  setAutoCheckUpdate,
  updateView,
  useUpdateState,
} from '../lib/update'
import { MIN_NEW_PASSWORD, newPasswordProblem, recommendedStore, STORE_CHOICES, type StoreChoice } from '../lib/secretStore'
import { getReviewSettings, saveReviewSettings, type RefineMode } from '../lib/features'
import { setAutoFold, useAutoFold } from '../lib/sidebar'
import { setTheme, THEMES, useTheme, type Theme } from '../lib/theme'
import { Connections, OutLink } from './settings/Connections'
import { Share } from './settings/Share'
import { StageModels } from './settings/StageModels'

const SETTINGS_TABS = ['connections', 'appearance', 'budgetShare', 'data'] as const
type SettingsTab = (typeof SETTINGS_TABS)[number]

export function Settings() {
  const { t, i18n } = useTranslation()
  const theme = useTheme()
  const autoFold = useAutoFold()
  const updateState = useUpdateState()
  const updateVer = inDesktop() ? badgeVersion(updateState) : null
  const [tab, setTab] = useState<SettingsTab>('connections')

  const onTabKey = (e: KeyboardEvent<HTMLButtonElement>, idx: number) => {
    let next: number | null = null
    if (e.key === 'ArrowRight') next = (idx + 1) % SETTINGS_TABS.length
    else if (e.key === 'ArrowLeft') next = (idx - 1 + SETTINGS_TABS.length) % SETTINGS_TABS.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = SETTINGS_TABS.length - 1
    if (next === null) return
    e.preventDefault()
    const target = SETTINGS_TABS[next]
    setTab(target)
    document.getElementById(`settings-tab-${target}`)?.focus()
  }

  return (
    <Page className="max-w-[760px] space-y-5">
      <h1 className="mb-2 text-display">{t('settings.title')}</h1>
      <div
        role="tablist"
        aria-label={t('settings.tabsLabel')}
        className="flex flex-wrap gap-1.5 border-b border-line pb-3"
      >
        {SETTINGS_TABS.map((id, idx) => {
          const active = tab === id
          return (
            <button
              key={id}
              id={`settings-tab-${id}`}
              type="button"
              role="tab"
              aria-selected={active}
              aria-controls={`settings-panel-${id}`}
              tabIndex={active ? 0 : -1}
              onClick={() => setTab(id)}
              onKeyDown={(e) => onTabKey(e, idx)}
              className={`inline-flex h-9 items-center gap-1.5 rounded-full px-4 text-[13px] font-medium whitespace-nowrap transition-colors duration-150 ${
                active ? 'bg-moss text-on-moss' : 'bg-paper-sunk/60 text-ink-muted hover:bg-paper-sunk hover:text-ink'
              }`}
            >
              {t(`settings.tabs.${id}`)}
              {id === 'data' && updateVer && (
                <>
                  <span aria-hidden className={`size-2 rounded-full ${active ? 'bg-on-moss' : 'bg-amber'}`} />
                  <span className="sr-only">{t('update.badgeSr', { version: updateVer })}</span>
                </>
              )}
            </button>
          )
        })}
      </div>

      {tab === 'connections' && (
        <div role="tabpanel" id="settings-panel-connections" aria-labelledby="settings-tab-connections" className="space-y-5">
          <SecretStore />
          <Connections />
          <StageModels />
          <ReviewDefaults />
          <Probe />
        </div>
      )}
      {tab === 'appearance' && (
        <div role="tabpanel" id="settings-panel-appearance" aria-labelledby="settings-tab-appearance" className="space-y-5">
          <Card title={t('settings.appearance')}>
            <div className="space-y-3 text-sm">
              <Segmented
                label={t('settings.language')}
                value={i18n.language}
                onChange={(l) => setLang(l as Lang)}
                options={LANGS.map((l: Lang) => ({ value: l, label: l === 'vi' ? 'Tiếng Việt' : 'English' }))}
              />
              <Segmented
                label={t('settings.theme')}
                value={theme}
                onChange={(v) => setTheme(v as Theme)}
                options={THEMES.map((v) => ({ value: v, label: t(`settings.themes.${v}`) }))}
              />
              <label className="flex cursor-pointer items-start gap-3 pt-1">
                <input type="checkbox" className="mt-0.5 size-4 accent-moss" checked={autoFold} onChange={(e) => setAutoFold(e.target.checked)} />
                <span>
                  <span className="font-medium">{t('settings.autoFold')}</span>
                  <span className="block text-ink-muted">{t('settings.autoFoldHint')}</span>
                </span>
              </label>
            </div>
          </Card>
        </div>
      )}
      {tab === 'budgetShare' && (
        <div role="tabpanel" id="settings-panel-budgetShare" aria-labelledby="settings-tab-budgetShare" className="space-y-5">
          <BudgetCard />
          <Share />
        </div>
      )}
      {tab === 'data' && (
        <div role="tabpanel" id="settings-panel-data" aria-labelledby="settings-tab-data" className="space-y-5">
          <Folders />
          {inDesktop() && <Updates />}
        </div>
      )}
    </Page>
  )
}

/** One real call with the translate model on a fixed line: does it answer in our format, how
 * fast, at what cost. Paid (capped at 0.05 USD server-side), so it asks first. */
function Probe() {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const run = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('probe.ask')))) return null
      return unwrap(await (await api()).POST('/api/v1/probe', { body: { model: null } }))
    },
  })
  const r = run.data
  return (
    <Card title={t('probe.title')}>
      <div className="space-y-2 text-sm">
        <p className="text-ink-muted">{t('probe.hint')}</p>
        <Button variant="ghost" onClick={() => run.mutate()} disabled={run.isPending}>
          {run.isPending ? t('probe.running') : t('probe.run')}
        </Button>
        {run.isError && <ErrorBox error={run.error} />}
        {r && (
          <div className="space-y-1">
            <p>
              <Badge tone={r.ok ? 'green' : 'red'}>{r.ok ? t('probe.ok') : t('probe.bad')}</Badge>{' '}
              <span className="font-medium">{r.model}</span>
            </p>
            <p className="text-ink-muted">
              {t('probe.stats', {
                ms: r.latency_ms,
                input: r.input_tokens,
                output: r.output_tokens,
                cost: r.cost_usd.toFixed(5),
              })}
            </p>
            {r.problem && <p className="text-rust">{r.problem}</p>}
            {r.text && <p className="font-serif">{r.text}</p>}
          </div>
        )}
      </div>
    </Card>
  )
}

function Updates() {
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

/** The spending cap per volume: a run stops before a call would pass it. */
/** Where the library lives: testers could not find their books or the database. */
function Folders() {
  const { t } = useTranslation()
  const folders = useQuery({
    queryKey: ['folders'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/folders')),
  })
  const open = useMutation({
    mutationFn: async () => {
      const r = await (await api()).POST('/api/v1/open-data-folder')
      if (!r.response.ok) unwrap(r)
    },
  })
  if (folders.isPending) return <Loading />
  if (folders.isError) return <ErrorBox error={folders.error} onRetry={() => void folders.refetch()} />
  return (
    <Card title={t('folders.title')}>
      <dl className="space-y-3 text-sm">
        <div>
          <dt className="text-ink-muted">{t('folders.data')}</dt>
          <dd className="select-all break-all font-mono text-xs">{folders.data.data}</dd>
        </div>
        <div>
          <dt className="text-ink-muted">{t('folders.config')}</dt>
          <dd className="select-all break-all font-mono text-xs">{folders.data.config}</dd>
        </div>
      </dl>
      <div className="mt-3">
        <Button variant="ghost" onClick={() => open.mutate()} disabled={open.isPending}>
          {t('folders.open')}
        </Button>
      </div>
      {open.isError && <ErrorBox error={open.error} />}
    </Card>
  )
}

function BudgetCard() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const budget = useQuery({
    queryKey: ['budget'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/budget')),
  })
  const [typed, setTyped] = useState<string | null>(null)
  const save = useMutation({
    mutationFn: async (usd: number) =>
      unwrap(await (await api()).PUT('/api/v1/settings/budget', { body: { budget_usd: usd } })),
    onSuccess: (data) => {
      qc.setQueryData(['budget'], data)
      setTyped(null)
      void qc.invalidateQueries({ queryKey: ['volume'] }) // plans quote the cap
    },
  })
  if (budget.isPending) return <Loading />
  if (budget.isError) return <ErrorBox error={budget.error} onRetry={() => void budget.refetch()} />
  const current = budget.data?.budget_usd ?? null
  const text = typed ?? (current === null ? '' : String(current))
  const usd = parseBudget(text)
  return (
    <Card title={t('budget.title')}>
      <div className="space-y-3 text-sm">
        <p className="text-ink-muted">{current === null ? t('budget.off') : t('budget.hint')}</p>
        <div className="flex flex-wrap items-center gap-2">
          <input
            inputMode="decimal"
            aria-label={t('budget.field')}
            value={text}
            onChange={(e) => setTyped(e.target.value)}
            className={`${BOX} w-32`}
          />
          <span className="text-ink-muted">USD</span>
          <Button onClick={() => usd !== null && save.mutate(usd)} disabled={usd === null || usd === current || save.isPending}>
            {t('budget.save')}
          </Button>
        </div>
        {typed !== null && usd === null && <p className="text-rust">{t('budget.invalid')}</p>}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}

function SecretStore() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [picked, setPicked] = useState<StoreChoice | null>(null)
  const [changing, setChanging] = useState(false)
  const store = useQuery({
    queryKey: ['secrets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/secrets')),
  })
  const done = () => {
    setPassword('') // the master password never outlives the request
    setAgain('')
    setPicked(null)
    setChanging(false)
    void qc.invalidateQueries({ queryKey: ['secrets'] })
    void qc.invalidateQueries({ queryKey: ['connections'] })
  }
  const setup = useMutation({
    mutationFn: async (backend: StoreChoice) =>
      unwrap(
        await (await api()).POST('/api/v1/secrets/setup', {
          body: { backend, password: backend === 'vault' ? password : null },
        }),
      ),
    onSuccess: done,
  })
  const unlock = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/secrets/unlock', { body: { password } })),
    onSuccess: done,
  })
  const lock = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/secrets/lock')),
    onSuccess: done,
  })

  if (store.isPending) return <Loading />
  if (store.isError) return <ErrorBox error={store.error} onRetry={() => void store.refetch()} />
  const s = store.data
  const recommended = recommendedStore(s.probe_ok)
  const selected = picked ?? (!s.choice ? recommended : null)
  const creating = !s.vault_exists
  const problem = creating ? newPasswordProblem(password, again) : password ? '' : 'short'
  const pwd = (label: string, value: string, set: (v: string) => void, auto: string) => (
    <input
      type="password"
      autoComplete={auto}
      aria-label={label}
      placeholder={label}
      value={value}
      onChange={(e) => set(e.target.value)}
      className={`${BOX} w-56`}
    />
  )
  const choosing = !s.choice || changing
  return (
    <Card title={t('settings.store')}>
      <div className="space-y-3 text-sm">
        {s.choice && (
          <p>
            {t('settings.storeChoice', { choice: t(`settings.choices.${s.choice}`) })}{' '}
            <span className="text-ink-muted">{t(`settings.storeHow.${s.choice}`)}</span>
          </p>
        )}
        {s.locked && !changing && (
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="amber">{t('settings.locked')}</Badge>
            {pwd(t('settings.password'), password, setPassword, 'current-password')}
            <Button onClick={() => unlock.mutate()} disabled={!password || unlock.isPending}>
              {t('settings.unlock')}
            </Button>
          </div>
        )}
        {s.choice && !changing && (
          <div className="flex flex-wrap gap-2">
            {s.choice === 'vault' && s.open && (
              <Button variant="ghost" onClick={() => lock.mutate()}>
                {t('settings.lock')}
              </Button>
            )}
            <Button variant="ghost" onClick={() => setChanging(true)}>
              {t('settings.changeStore')}
            </Button>
          </div>
        )}
        {choosing && (
          <fieldset className="space-y-2">
            <legend className="mb-1">{s.choice ? t('settings.changeStoreNote') : t('settings.storeIntro')}</legend>
            {STORE_CHOICES.map((c) => (
              <label key={c} className="flex cursor-pointer items-start gap-3 rounded-md border border-line p-3">
                <input
                  type="radio"
                  name="secret-store"
                  className="mt-1 accent-moss"
                  checked={selected === c}
                  disabled={c === 'keyring' && s.probe_ok === false}
                  onChange={() => setPicked(c)}
                />
                <span>
                  <span className="font-medium">{t(`settings.use.${c}`)}</span>{' '}
                  {c === recommended && <Badge tone="green">{t('settings.recommended')}</Badge>}
                  <span className="block text-ink-muted">
                    {c === 'keyring' && s.probe_ok === false ? t('settings.keyringBroken') : t(`settings.storeHow.${c}`)}
                  </span>
                </span>
              </label>
            ))}
            {selected === 'vault' && (
              <div className="space-y-2 pl-1">
                <div className="flex flex-wrap items-center gap-2">
                  {pwd(t('settings.password'), password, setPassword, creating ? 'new-password' : 'current-password')}
                  {creating && pwd(t('settings.passwordAgain'), again, setAgain, 'new-password')}
                </div>
                {creating && password !== '' && problem && (
                  <p className="text-ink-muted">
                    {problem === 'short' ? t('settings.passwordShort', { min: MIN_NEW_PASSWORD }) : t('settings.passwordMismatch')}
                  </p>
                )}
                {creating && <p className="text-amber">{t('settings.forgetWarning')}</p>}
              </div>
            )}
            <div className="flex flex-wrap gap-2 pt-1">
              <Button
                onClick={() => selected && setup.mutate(selected)}
                disabled={!selected || (selected === 'vault' && problem !== '') || setup.isPending}
              >
                {selected === 'vault' && !creating ? t('settings.unlock') : t('settings.chooseStore')}
              </Button>
              {changing && (
                <Button variant="ghost" onClick={() => { setChanging(false); setPicked(null) }}>
                  {t('settings.cancelChange')}
                </Button>
              )}
            </div>
          </fieldset>
        )}
        {[setup, unlock, lock].map((m, i) => m.isError && <ErrorBox key={i} error={m.error} />)}
      </div>
    </Card>
  )
}

function ReviewDefaults() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [savedNotice, setSavedNotice] = useState(false)
  const query = useQuery({
    queryKey: ['review-settings'],
    queryFn: getReviewSettings,
  })
  const save = useMutation({
    mutationFn: saveReviewSettings,
    onSuccess: (next) => {
      qc.setQueryData(['review-settings'], next)
      setSavedNotice(true)
      window.setTimeout(() => setSavedNotice(false), 2500)
    },
  })
  if (query.isPending) return <Loading />
  if (query.isError) return <ErrorBox error={query.error} onRetry={() => void query.refetch()} />
  const data = query.data
  return (
    <Card title={t('review.settingsTitle')}>
      <div className="space-y-4 text-sm">
        <p className="text-ink-muted">{t('review.settingsHint')}</p>
        <Segmented
          label={t('review.refineMode')}
          value={data.refine_mode}
          onChange={(v) => save.mutate({ ...data, refine_mode: v as RefineMode })}
          options={[
            { value: 'session', label: t('review.refineModes.session') },
            { value: 'editor', label: t('review.refineModes.editor') },
          ]}
        />
        <label className="flex cursor-pointer items-start gap-3">
          <input
            type="checkbox"
            className="mt-0.5 size-4 accent-moss"
            checked={data.auto_review}
            onChange={(e) => save.mutate({ ...data, auto_review: e.target.checked })}
          />
          <span>
            <span className="font-medium">{t('review.autoReviewToggle')}</span>
            <span className="block text-xs text-ink-muted">{t('review.autoReviewHint')}</span>
          </span>
        </label>
        {savedNotice && <p className="text-xs text-moss">{t('review.saved')}</p>}
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </Card>
  )
}
