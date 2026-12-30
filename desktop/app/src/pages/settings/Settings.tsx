// Settings: appearance, where keys are kept, the AI connections, then what each step
// translates with (a saved key can be applied to every step from its connection row).
import { useMutation, useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { ChevronDownIcon } from '../../components/icons'
import { Button, Card, ErrorBox, Loading, Page, Segmented } from '../../components/ui'
import { TabPanel, Tabs } from '../../components/Tabs'
import { LANGS, setLang, type Lang } from '../../i18n'
import { inDesktop } from '../../lib/desktop/desktop'
import { badgeVersion, useUpdateState } from '../../lib/desktop/update'
import { setAutoFold, useAutoFold } from '../../lib/ui/sidebar'
import { storeNeeds } from '../../lib/ui/secretStore'
import { setTheme, THEMES, useTheme, type Theme } from '../../lib/ui/theme'
import { Connections } from './Connections'
import { Share } from './Share'
import { StageModels } from './StageModels'
import { BudgetCard } from './BudgetCard'
import { Probe } from './Probe'
import { ReviewDefaults } from './ReviewDefaults'
import { SecretStore } from './SecretStore'
import { useSecretStore } from './useConnections'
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

  return (
    <Page className="max-w-[760px] space-y-5">
      <h1 className="mb-2 text-display">{t('settings.title')}</h1>
      <Tabs
        id="settings"
        label={t('settings.tabsLabel')}
        value={tab}
        onChange={setTab}
        tabs={SETTINGS_TABS.map((id) => ({
          id,
          label: (
            <>
              {t(`settings.tabs.${id}`)}
              {id === 'data' && updateVer && (
                <>
                  <span aria-hidden className="size-2 rounded-full bg-amber group-aria-selected:bg-on-moss" />
                  <span className="sr-only">{t('update.badgeSr', { version: updateVer })}</span>
                </>
              )}
            </>
          ),
        }))}
      />

      {tab === 'connections' && (
        <TabPanel id="settings" tab="connections">
          <ConnectionsTab />
        </TabPanel>
      )}
      {tab === 'appearance' && (
        <TabPanel id="settings" tab="appearance">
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
        </TabPanel>
      )}
      {tab === 'budgetShare' && (
        <TabPanel id="settings" tab="budgetShare">
          <BudgetCard />
          <Share />
        </TabPanel>
      )}
      {tab === 'data' && (
        <TabPanel id="settings" tab="data">
          <Folders />
          {inDesktop() && <Updates />}
        </TabPanel>
      )}
    </Page>
  )
}

/** A key is all most readers need: where it is kept is one line, and the model of each step, the
 *  review and the test call wait under one heading. */
function ConnectionsTab() {
  const { t } = useTranslation()
  const store = useSecretStore()
  const needs = store.data ? storeNeeds(store.data) : null
  const stages = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  return (
    <>
      {needs && <SecretStore />}
      <Connections />
      {!needs && <SecretStore />}
      <details className="group">
        <summary className="flex min-h-11 cursor-pointer list-none flex-wrap items-center gap-x-3 px-1 [&::-webkit-details-marker]:hidden">
          <ChevronDownIcon className="size-4 text-ink-muted transition-transform duration-150 group-open:rotate-180" />
          <span className="text-subheading">{t('settings.advanced')}</span>
          {stages.data && <span className="text-sm text-ink-muted">{t('settings.advancedNow', { model: stages.data.translate })}</span>}
        </summary>
        <div className="mt-3 space-y-5">
          <StageModels />
          <ReviewDefaults />
          <Probe />
        </div>
      </details>
    </>
  )
}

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
