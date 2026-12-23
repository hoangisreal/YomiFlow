// Settings: appearance, where keys are kept, the AI connections, then what each step
// translates with (a saved key can be applied to every step from its connection row).
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { Button, Card, ErrorBox, Loading, Page, Segmented } from '../../components/ui'
import { LANGS, setLang, type Lang } from '../../i18n'
import { inDesktop } from '../../lib/desktop/desktop'
import { badgeVersion, useUpdateState } from '../../lib/desktop/update'
import { setAutoFold, useAutoFold } from '../../lib/ui/sidebar'
import { setTheme, THEMES, useTheme, type Theme } from '../../lib/ui/theme'
import { Connections } from './Connections'
import { Share } from './Share'
import { StageModels } from './StageModels'
import { BudgetCard } from './BudgetCard'
import { Probe } from './Probe'
import { ReviewDefaults } from './ReviewDefaults'
import { SecretStore } from './SecretStore'
import { Updates } from './Updates'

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
