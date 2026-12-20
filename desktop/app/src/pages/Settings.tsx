// Settings: appearance, where keys are kept, the AI connections, then what each step
// translates with (a saved key can be applied to every step from its connection row).
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../api/client'
import { Badge, BOX, Button, Card, ErrorBox, Loading, Page, Segmented } from '../components/ui'
import { LANGS, setLang, type Lang } from '../i18n'
import { parseBudget, useConfirm } from '../lib/confirm'
import { checkUpdate, inDesktop, installUpdate } from '../lib/desktop'
import { RELEASES_URL, updateView } from '../lib/update'
import { MIN_NEW_PASSWORD, newPasswordProblem, recommendedStore, STORE_CHOICES, type StoreChoice } from '../lib/secretStore'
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
              className={`h-9 rounded-full px-4 text-[13px] font-medium whitespace-nowrap transition-colors duration-150 ${
                active ? 'bg-moss text-on-moss' : 'bg-paper-sunk/60 text-ink-muted hover:bg-paper-sunk hover:text-ink'
              }`}
            >
              {t(`settings.tabs.${id}`)}
            </button>
          )
        })}
      </div>

      {tab === 'connections' && (
        <div role="tabpanel" id="settings-panel-connections" aria-labelledby="settings-tab-connections" className="space-y-5">
          <SecretStore />
          <Connections />
          <StageModels />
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
  const { t } = useTranslation()
  const confirm = useConfirm()
  const check = useMutation({ mutationFn: checkUpdate })
  const install = useMutation({
    mutationFn: async (version: string) => {
      // Ask first: nothing is downloaded or installed in the background.
      if (await confirm(t('update.confirm', { version }))) await installUpdate()
    },
  })
  const info = check.data
  const view = info ? updateView(info) : null
  return (
    <Card title={t('update.title')}>
      <div className="space-y-2 text-sm">
        {info && <p>{t('update.current', { version: info.current })}</p>}
        {info?.version && <p>{t('update.available', { version: info.version })}</p>}
        {view?.note && <p>{t(`update.${view.note}`)}</p>}
        {view?.link && (
          <p>
            <OutLink href={RELEASES_URL}>{t('update.releases')}</OutLink>
          </p>
        )}
        {/* Not ErrorBox: it adds its own "Error:" prefix to what update.failed already says. */}
        {[check.error, install.error].map(
          (err, i) =>
            err && (
              <p key={i} role="alert" className="text-rust">
                {t('update.failed', { error: err instanceof Error ? err.message : String(err) })}
              </p>
            ),
        )}
        <div className="flex gap-2">
          <Button variant="ghost" onClick={() => check.mutate()} disabled={check.isPending}>
            {check.isPending ? t('update.checking') : t('update.check')}
          </Button>
          {info?.version && view?.install && (
            <Button onClick={() => install.mutate(info.version ?? '')} disabled={install.isPending}>
              {t('update.install')}
            </Button>
          )}
        </div>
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
