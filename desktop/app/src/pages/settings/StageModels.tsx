// Model per pipeline step (ADR-0008): pick a provider from the connections, then a model from
// its suggestions and the list it reports (loaded on its own), or type one; "Thử" tests it.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { SearchSelect } from '../../components/SearchSelect'
import { BOX, Button, Card, ErrorBox, Loading } from '../../components/ui'
import { useConfirm } from '../../lib/confirm'
import { GROUPS, useConnections } from './useConnections'

type Conn = Schemas['ConnectionView']
type Stages = Schemas['StageModels']

const STEPS = ['translate', 'prescan_map', 'prescan_reduce'] as const
const FIELD = BOX

function split(spec: string): [string, string] {
  const at = spec.indexOf(':')
  return at < 0 ? [spec, ''] : [spec.slice(0, at), spec.slice(at + 1)]
}

const complete = (spec: string) => split(spec).every(Boolean)

export function StageModels() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const conns = useConnections()
  const saved = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const [draft, setDraft] = useState<Stages | null>(null)
  const save = useMutation({
    mutationFn: async (body: Stages) => unwrap(await (await api()).PUT('/api/v1/stage-models', { body })),
    onSuccess: (data) => {
      qc.setQueryData(['stage-models'], data)
      setDraft(null)
    },
  })

  if (saved.isPending || conns.isPending) return <Loading />
  if (saved.isError) return <ErrorBox error={saved.error} onRetry={() => void saved.refetch()} />
  const value = draft ?? saved.data
  const chain = value.translate_chain ?? []
  const set = (patch: Partial<Stages>) => setDraft({ ...value, ...patch })
  const list = conns.data ?? []
  const ok = [...STEPS.map((s) => value[s]), ...chain, value.fallback ?? 'x:x'].every(complete)

  return (
    <Card title={t('models.title')}>
      <div className="space-y-4 text-sm">
        <p className="text-ink-muted">{t('models.hint')}</p>
        {STEPS.map((s) => (
          <ModelPicker key={s} label={t(`models.stage.${s}`)} value={value[s]} conns={list} onChange={(v) => set({ [s]: v })} />
        ))}
        <div className="space-y-2">
          <p className="font-medium">{t('models.chain')}</p>
          {chain.map((spec, i) => (
            <ModelPicker
              key={i}
              name={t('models.chainItem', { n: i + 1 })}
              value={spec}
              conns={list}
              onChange={(v) => set({ translate_chain: chain.map((c, j) => (j === i ? v : c)) })}
              onRemove={() => set({ translate_chain: chain.filter((_, j) => j !== i) })}
              optional
            />
          ))}
          {chain.length < 8 && (
            <Button variant="ghost" onClick={() => set({ translate_chain: [...chain, value.translate] })}>
              {t('models.addChain')}
            </Button>
          )}
        </div>
        <div className="space-y-2">
          <label className="flex items-center gap-2 font-medium">
            <input
              type="checkbox"
              checked={value.fallback != null}
              onChange={(e) => set({ fallback: e.target.checked ? value.translate : null })}
            />
            {t('models.fallback')}
          </label>
          {value.fallback != null && (
            <ModelPicker
              name={t('models.fallbackName')}
              value={value.fallback}
              conns={list}
              onChange={(v) => set({ fallback: v })}
              optional
            />
          )}
        </div>
        <div className="flex gap-2">
          <Button onClick={() => draft && save.mutate(draft)} disabled={!draft || !ok || save.isPending}>
            {t('models.save')}
          </Button>
          {draft && (
            <Button variant="ghost" onClick={() => setDraft(null)}>
              {t('models.cancel')}
            </Button>
          )}
        </div>
        {save.isError && <ErrorBox error={save.error} />}
        <ThinkingSetting />
      </div>
    </Card>
  )
}

const THINKING_LEVELS = ['off', 'low', 'high'] as const
type ThinkingLevel = (typeof THINKING_LEVELS)[number]

/** Optional reasoning effort ([run] thinking), tucked under Advanced: off/low is the safest
 * default for plain translation, while low can help read-ahead and editorial passes. */
function ThinkingSetting() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const saved = useQuery({
    queryKey: ['thinking'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/thinking')),
  })
  const [draft, setDraft] = useState<ThinkingLevel | null>(null)
  const save = useMutation({
    mutationFn: async (thinking: ThinkingLevel) =>
      unwrap(await (await api()).PUT('/api/v1/settings/thinking', { body: { thinking } })),
    onSuccess: (data) => {
      qc.setQueryData(['thinking'], data)
      setDraft(null)
    },
  })
  if (saved.isPending || saved.isError) return null
  const current = saved.data.thinking as ThinkingLevel
  const value = draft ?? current
  return (
    <details className="border-t border-line pt-3">
      <summary className="cursor-pointer font-medium text-ink-muted hover:text-ink">
        {t('thinking.summary')}
      </summary>
      <div className="mt-3 space-y-2">
        <p className="text-ink-muted">{t('thinking.hint')}</p>
        <div className="flex flex-wrap items-center gap-2">
          <select
            aria-label={t('thinking.label')}
            value={value}
            onChange={(e) => setDraft(e.target.value as ThinkingLevel)}
            className={FIELD}
          >
            {THINKING_LEVELS.map((lvl) => (
              <option key={lvl} value={lvl}>
                {t(`thinking.options.${lvl}`)}
              </option>
            ))}
          </select>
          <Button
            variant="ghost"
            onClick={() => draft && save.mutate(draft)}
            disabled={!draft || draft === current || save.isPending}
          >
            {t('thinking.save')}
          </Button>
        </div>
        {save.isError && <ErrorBox error={save.error} />}
      </div>
    </details>
  )
}

// What a model picker can list: OpenAI-compatible endpoints (GET /models), codex's local catalog
// and ACP agents (the models a session offers). All free, so the list loads on its own.
function canList(conn: Conn | undefined): boolean {
  if (!conn || conn.status !== 'ready') return false
  if (conn.kind === 'acp_agent' || conn.kind === 'chatgpt_plan') return true
  return Boolean(conn.base_url) && (conn.kind === 'api_key' || conn.kind === 'local')
}

export function ModelPicker({
  label,
  name,
  value,
  conns,
  onChange,
  onRemove,
  optional = false,
}: {
  label?: string // shown above the picker
  name?: string // for screen readers when there is no visible label (chain, fallback)
  value: string
  conns: Conn[]
  onChange: (spec: string) => void
  onRemove?: () => void
  optional?: boolean // backup and refusal models: one that cannot run is skipped, not fatal
}) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const who = label ?? name ?? ''
  const [provider, model] = split(value)
  const conn = conns.find((c) => c.id === provider)
  const listable = canList(conn)
  // One request per provider however many pickers use it; kept for 10 minutes.
  const listed = useQuery({
    queryKey: ['models', provider],
    enabled: listable,
    staleTime: 10 * 60_000,
    retry: false,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/connections/{conn_id}/models', { params: { path: { conn_id: provider } } })),
  })
  const first = listable ? listed.data?.models[0] : undefined
  const fetched = listable ? (listed.data?.models ?? []) : []
  const options = [...new Set([...(conn?.suggested_models ?? []), ...fetched, ...(model ? [model] : [])])]
  // A provider just picked has no model yet: take the first one it lists.
  const pickFirst = !model && first ? `${provider}:${first}` : null
  useEffect(() => {
    if (pickFirst) onChange(pickFirst)
    // onChange is a new function each render; only a newly listed first model matters here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pickFirst])
  const test = useMutation({
    mutationFn: async (spec: string) => {
      if (!(await confirm(t('models.testAsk', { model: spec })))) return null
      return unwrap(await (await api()).POST('/api/v1/probe', { body: { model: spec } }))
    },
  })
  const tested = test.data && test.variables === value ? test.data : null
  const choices = conns
  return (
    <div className="space-y-1">
      {label && <p className="font-medium">{label}</p>}
      <div className="flex flex-wrap items-center gap-2">
        <select
          aria-label={`${who} ${t('models.provider')}`}
          value={provider}
          onChange={(e) => {
            const next = conns.find((c) => c.id === e.target.value)
            onChange(`${e.target.value}:${next?.suggested_models[0] ?? ''}`)
          }}
          className={FIELD}
        >
          {!conn && <option value={provider}>{provider || t('models.chooseProvider')}</option>}
          {GROUPS.map((g) => {
            const inGroup = choices.filter((c) => c.group === g)
            return (
              inGroup.length > 0 && (
                <optgroup key={g} label={t(`providers.group.${g}`)}>
                  {inGroup.map((c) => (
                    <option key={c.id} value={c.id}>
                      {c.status === 'ready' ? c.label : `${c.label} (${t(`settings.status.${c.status}`)})`}
                    </option>
                  ))}
                </optgroup>
              )
            )
          })}
        </select>
        {/* Typed into to filter: a gateway lists hundreds of models. A <datalist> was never shown
            by WebKitGTK (the Linux app); a name that is not listed can still be used as typed. */}
        <SearchSelect
          label={`${who} ${t('models.model')}`}
          value={model}
          options={options}
          onChange={(m) => onChange(`${provider}:${m.trim()}`)}
          placeholder={t('models.search')}
          typedLabel={(name) => t('models.useTyped', { name })}
          empty={t('models.noMatch')}
          className="min-w-56 flex-1"
        />
        <Button variant="ghost" onClick={() => test.mutate(value)} disabled={!complete(value) || test.isPending}>
          {test.isPending ? t('models.testing') : t('models.test')}
        </Button>
        {onRemove && (
          <Button variant="ghost" onClick={onRemove}>
            {t('models.remove')}
          </Button>
        )}
      </div>
      {listable && (
        <p className={listed.data?.problem ? 'text-rust' : 'text-ink-muted'}>
          {listed.isFetching
            ? t('models.listing')
            : listed.data?.problem || (listed.data && t('models.fetched', { count: listed.data.models.length }))}{' '}
          {!listed.isFetching && (
            <button type="button" className="underline hover:text-ink" onClick={() => void listed.refetch()}>
              {t('models.refresh')}
            </button>
          )}
        </p>
      )}
      {/* services.translator leaves such a model out with a warning: say so here. */}
      {optional && conn && conn.status !== 'ready' && <p className="text-amber">{t('models.skipped')}</p>}
      {listed.isError && <ErrorBox error={listed.error} />}
      {test.isError && <ErrorBox error={test.error} />}
      {tested && (
        <p className={tested.ok ? 'text-moss' : 'text-rust'}>
          {tested.ok ? t('models.testOk', { ms: tested.latency_ms }) : t('models.testBad', { problem: tested.problem })}
        </p>
      )}
    </div>
  )
}
