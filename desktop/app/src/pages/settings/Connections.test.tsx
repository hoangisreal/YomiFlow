// @vitest-environment happy-dom
// Saving an API key tells at once whether the provider takes it.
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ConfirmProvider } from '../../components/ConfirmProvider'
import i18n from '../../i18n'
import { Connections } from './Connections'
import { ReviewDefaults } from './ReviewDefaults'
import { SecretStore } from './SecretStore'
import { StageModels } from './StageModels'

vi.mock('../../lib/desktop/sidecar', () => ({ sidecar: async () => ({ base: 'http://127.0.0.1:1', token: 't' }) }))

const REFUSED = 'HTTP 401: invalid api key'
let keys: Record<string, string> = {}
let claudeOn = false
let stages: unknown // the last saved
let probed: unknown
let store: { choice: string | null; open: boolean; locked: boolean; probe_ok: boolean | null }
let noKeyring = false
let elsewhere = false // the vault was chosen outside this page, which has not heard of it
let setups: unknown[] = []
let listed: string[] = [] // providers asked for their models, in order

const conn = (id: string, base_url: string | null) => ({
  id, kind: 'api_key', preset: id, label: id, safety: 'official', badge: '', status: keys[id] ? 'ready' : 'missing_key', note: '',
  secret: { name: `${id}_KEY`, configured: Boolean(keys[id]), source: keys[id] ? 'store' : 'none', backend: 'session', last4: keys[id]?.slice(-4) ?? null },
  group: 'official', custom: false, base_url, key_url: '', docs_url: '', suggested_models: ['m1'],
})

const claude = () => ({
  ...conn('claude-cli', null), kind: 'plan_cli', group: 'plan', safety: 'conditional', secret: null, status: claudeOn ? 'ready' : 'disabled',
})

function answer(method: string, path: string, body: Record<string, string> | null): unknown {
  const secret = /^\/connections\/(\w+)\/secret$/.exec(path)
  if (method === 'PUT' && secret) {
    keys[secret[1]] = String(body?.value)
    return conn(secret[1], '').secret
  }
  const models = /^\/connections\/(\w+)\/models$/.exec(path)
  if (models) {
    listed.push(models[1])
    return keys[models[1]] === 'good-key' ? { models: ['m1', 'm2'], problem: '' } : { models: [], problem: REFUSED }
  }
  if (path === '/probe') probed = body
  if (path === '/probe') return { model: 'used:m1', ok: false, text: '', problem: `probe ${REFUSED}`, latency_ms: 1, input_tokens: 0, cache_hit_tokens: 0, output_tokens: 0, cost_usd: 0 }
  // "native" has no OpenAI-compatible endpoint, so there is no model list to ask for.
  if (path === '/connections/claude-cli/enabled') {
    claudeOn = Boolean((body as unknown as { enabled: boolean }).enabled)
    return claude()
  }
  if (path === '/connections') return [claude(), conn('used', 'https://used.invalid/v1'), conn('spare', 'https://spare.invalid/v1'), conn('native', null)]
  if (path === '/secrets') return store
  if (path === '/secrets/setup') {
    setups.push(body)
    if (elsewhere) store = { choice: 'vault', open: false, locked: true, probe_ok: null }
    else store = noKeyring ? { ...store, probe_ok: false } : { ...store, choice: 'keyring', open: true, probe_ok: true }
    return store.open ? store : undefined
  }
  if (method === 'PUT' && path === '/stage-models') return (stages = body)
  if (path === '/stage-models') return { translate: 'used:m1', prescan_map: 'used:m1', prescan_reduce: 'used:m1', fallback: null, translate_chain: ['spare:m1'] }
  if (path === '/settings/thinking') return { thinking: 'low' }
  if (method === 'PUT' && path === '/settings/review') return body
  if (path === '/settings/review') return { refine_mode: 'session', auto_review: false }
  return undefined
}

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 30)) })

async function open() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, refetchOnWindowFocus: false } } })
  render(
    <QueryClientProvider client={qc}>
      <ConfirmProvider>
        <SecretStore />
        <Connections />
        <StageModels />
        <ReviewDefaults />
      </ConfirmProvider>
    </QueryClientProvider>,
  )
  await settle()
}

async function saveKey(id: string, value: string) {
  const field = `${i18n.t('settings.secret')} ${id}`
  if (!screen.queryByLabelText(field)) {
    const name = `${keys[id] ? i18n.t('settings.changeKey') : i18n.t('settings.addKey')} ${id}`
    fireEvent.click(screen.getByRole('button', { name }))
  }
  fireEvent.change(screen.getByLabelText(field), { target: { value } })
  fireEvent.click(screen.getByLabelText(field).parentElement!.querySelector('button')!)
  await settle()
}
const row = (id: string) => screen.getByLabelText(`${i18n.t('settings.secret')} ${id}`).closest('li')!

beforeEach(async () => {
  await i18n.changeLanguage('en')
  keys = { used: 'old-bad-key' }
  listed = []
  store = { choice: 'session', open: true, locked: false, probe_ok: null }
  noKeyring = false
  elsewhere = false
  setups = []
  HTMLDialogElement.prototype.showModal ??= function showModal(this: HTMLDialogElement) { this.setAttribute('open', '') }
  vi.stubGlobal('fetch', async (req: Request) => {
    const body = req.method === 'GET' ? null : ((await req.clone().json().catch(() => null)) as Record<string, string> | null)
    const out = answer(req.method, new URL(req.url).pathname.replace('/api/v1', ''), body)
    return new Response(JSON.stringify(out ?? { detail: 'nf' }), {
      status: out === undefined ? 404 : 200,
      headers: { 'content-type': 'application/json' },
    })
  })
})
afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('the first key', () => {
  beforeEach(() => {
    store = { choice: null, open: false, locked: false, probe_ok: null }
  })
  const field = () => screen.getByLabelText(`${i18n.t('settings.secret')} spare`)

  it('goes to the keyring of the system without a question about stores', async () => {
    await open()
    await saveKey('spare', 'good-key')
    expect(setups).toEqual([{ backend: null, password: null }]) // the server's default, not a change
    expect(keys.spare).toBe('good-key')
    await saveKey('spare', 'other-key')
    expect(setups).toHaveLength(1) // chosen by now
  })

  it('is not sent anywhere when there is no keyring: the row says to choose a store', async () => {
    noKeyring = true
    await open()
    await saveKey('spare', 'good-key')
    expect(keys.spare).toBeUndefined()
    expect(within(row('spare')).getByRole('alert')).toBeVisible()
    expect(within(row('spare')).getByText(i18n.t('settings.storeFirst.choose'))).toBeVisible()
    expect(field()).toBeDisabled()
  })

  it('is not sent when a store was chosen elsewhere meanwhile', async () => {
    elsewhere = true
    await open()
    await saveKey('spare', 'good-key')
    expect(keys.spare).toBeUndefined()
    expect(within(row('spare')).getByText(i18n.t('settings.storeFirst.unlock'))).toBeVisible()
  })

  it('may try a keyring again that failed before', async () => {
    store = { choice: 'keyring', open: false, locked: false, probe_ok: false }
    await open()
    fireEvent.click(screen.getByRole('radio', { name: new RegExp(i18n.t('settings.use.keyring')) }))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('settings.chooseStore') }))
    await settle()
    expect(setups).toEqual([{ backend: 'keyring', password: null }])
    expect(screen.getByText(i18n.t('settings.storeChoice', { choice: i18n.t('settings.choices.keyring') }))).toBeVisible()
    await saveKey('spare', 'good-key')
    expect(keys.spare).toBe('good-key')
  })

  it('waits for a locked vault', async () => {
    store = { choice: 'vault', open: false, locked: true, probe_ok: null }
    await open()
    fireEvent.click(screen.getByRole('button', { name: `${i18n.t('settings.addKey')} spare` }))
    expect(field()).toBeDisabled()
    expect(within(row('spare')).getByText(i18n.t('settings.storeFirst.unlock'))).toBeVisible()
  })
})

it('shows a provider saved while the first list is still loading', async () => {
  const usual = globalThis.fetch
  let saved = false
  let asked = 0
  let release = () => {}
  const held = new Promise<void>((done) => (release = done))
  const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } })
  const mine = { ...conn('mine', 'https://mine.invalid/v1'), group: 'custom', custom: true }
  vi.stubGlobal('fetch', async (req: Request) => {
    const path = new URL(req.url).pathname.replace('/api/v1', '')
    if (path === '/providers/mine') {
      saved = true
      return json(mine)
    }
    if (path !== '/connections') return usual(req)
    const list = saved ? [mine] : [] // as the server had it when asked
    if (++asked === 1) await held
    return json(list)
  })
  await open()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('providers.add') }))
  fireEvent.change(screen.getByLabelText(i18n.t('providers.name')), { target: { value: 'mine' } })
  fireEvent.change(screen.getByLabelText(i18n.t('providers.baseUrl')), { target: { value: 'https://mine.invalid/v1' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('providers.save') }))
  await settle()
  release()
  await settle()
  await waitFor(() => expect(screen.getByRole('button', { name: `${i18n.t('settings.addKey')} mine` })).toBeInTheDocument())
})

it('checks the key of a provider no step uses yet, when it is saved', async () => {
  await open()
  expect(listed).toEqual(['used']) // a visit asks nobody but the providers in use
  await saveKey('spare', 'bad-key')
  await waitFor(() => expect(row('spare')).toHaveTextContent(REFUSED))
  await saveKey('spare', 'good-key')
  await waitFor(() => expect(row('spare')).toHaveTextContent(i18n.t('models.fetched', { count: 2 })))
  expect(row('spare')).not.toHaveTextContent(REFUSED)
})

it('forgets what the old key got once a new one is saved', async () => {
  await open()
  fireEvent.click(screen.getAllByRole('button', { name: i18n.t('models.test') })[0])
  await settle()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
  await settle()
  await waitFor(() => expect(document.body).toHaveTextContent(`probe ${REFUSED}`))
  await saveKey('used', 'good-key')
  await waitFor(() => expect(document.body).not.toHaveTextContent(REFUSED))
})

it('says so when a key cannot be checked without a paid call', async () => {
  await open()
  await saveKey('native', 'any-key')
  await waitFor(() => expect(row('native')).toHaveTextContent(i18n.t('settings.keyUnchecked')))
  expect(listed).not.toContain('native')
})

it('the Claude plan is turned on only after its warning is accepted', async () => {
  claudeOn = false
  await open()
  fireEvent.click(await screen.findByRole('button', { name: new RegExp(i18n.t('providers.group.plan')) }))
  fireEvent.click(await screen.findByRole('button', { name: `${i18n.t('providers.details')} claude-cli` }))
  fireEvent.click(await screen.findByRole('button', { name: i18n.t('providers.turnOn') }))
  expect(await screen.findByText(i18n.t('providers.claudeAsk'))).toBeInTheDocument()
  expect(claudeOn).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
  expect(await screen.findByRole('button', { name: i18n.t('providers.turnOff') })).toBeInTheDocument()
  expect(claudeOn).toBe(true)
})

it('picks a reasoning effort for each step and tests a model at it', async () => {
  await open()
  const effort = (who: string) => screen.getByLabelText<HTMLSelectElement>(`${who} ${i18n.t('effort.label')}`)
  const step = (s: string) => effort(i18n.t(`models.stage.${s}`))
  // Before anything is picked: what a run uses. Reading ahead never followed [run] thinking.
  expect([step('translate').value, step('refine').value, step('prescan_map').value]).toEqual(['low', 'low', 'off'])
  const spare = effort(i18n.t('models.chainItem', { n: 1 }))
  expect(spare.selectedOptions[0]).toHaveTextContent(i18n.t('effort.follow', { level: 'Low' }))
  expect(document.body).toHaveTextContent(i18n.t('review.sameModel'))

  fireEvent.change(step('review'), { target: { value: 'medium' } })
  fireEvent.change(spare, { target: { value: 'high' } })
  fireEvent.change(step('translate'), { target: { value: 'off' } })
  fireEvent.click(screen.getAllByRole('button', { name: i18n.t('models.test') })[0])
  await settle()
  fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
  await settle()
  expect(probed).toEqual({ model: 'used:m1', thinking: 'off' })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('models.save') }))
  await settle()
  expect(stages).toMatchObject({ effort: { translate: 'off', review: 'medium', spares: { 'spare:m1': 'high' } } })
})

it('suggests more effort for reading the whole volume, until it is set', async () => {
  await open()
  const hint = i18n.t('review.wholeEffort')
  expect(document.body).not.toHaveTextContent(hint) // it reads a sample
  fireEvent.click(screen.getByText(i18n.t('review.depths.whole')))
  await settle()
  expect(document.body).toHaveTextContent(hint)
  const review = `${i18n.t('models.stage.review')} ${i18n.t('effort.label')}`
  fireEvent.change(screen.getByLabelText(review), { target: { value: 'medium' } })
  fireEvent.click(screen.getByRole('button', { name: i18n.t('models.save') }))
  await settle()
  expect(document.body).not.toHaveTextContent(hint)
})

it('names both models of the edit step once combined editing is chosen', async () => {
  const usual = globalThis.fetch
  vi.stubGlobal('fetch', async (req: Request) => {
    const own = req.method === 'GET' && new URL(req.url).pathname.endsWith('/stage-models')
    const res = await usual(req)
    return own ? new Response(JSON.stringify({ ...(await res.json()), review: 'spare:m1' }), { headers: res.headers }) : res
  })
  await open()
  expect(screen.getByText(i18n.t('models.refineModel', { model: 'used:m1' }))).toBeInTheDocument()
  fireEvent.click(screen.getByRole('radio', { name: new RegExp(`^${i18n.t('review.refineModes.both')}`) }))
  await settle()
  expect(screen.getByText(i18n.t('models.refineModel', { model: 'used:m1 + spare:m1' }))).toBeInTheDocument()
})
