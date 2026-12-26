// Model per pipeline step (ADR-0008): pick a provider from the connections, then a model from
// its suggestions and the list it reports (loaded on its own), or type one; "Thử" tests it at the
// reasoning effort picked beside it.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { SearchSelect } from '../../components/SearchSelect'
import { BOX, Button, Card, ErrorBox, Loading } from '../../components/ui'
import {
  changeSpare,
  EFFORTS,
  effortOf,
  reviewModel,
  setSpareEffort,
  spareEffort,
  withEffort,
  type Effort,
  type EffortStep,
} from '../../lib/jobs/stages'
import { useConfirm } from '../../lib/ui/confirm'
import { getReviewSettings } from '../../lib/ui/features'
import { canList, GROUPS, useConnections, useKeyChangedAt, useModelList } from './useConnections'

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
  // `[run] thinking`: the level of the steps that have none of their own.
  const run = useQuery({
    queryKey: ['thinking'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/settings/thinking')),
  })
  const review = useQuery({ queryKey: ['review-settings'], queryFn: getReviewSettings })
  const [draft, setDraft] = useState<Stages | null>(null)
  const save = useMutation({
    mutationFn: async (body: Stages) => unwrap(await (await api()).PUT('/api/v1/stage-models', { body })),
    onSuccess: (data) => {
      qc.setQueryData(['stage-models'], data)
      setDraft(null)
    },
  })

  if (saved.isPending || conns.isPending || run.isPending) return <Loading />
  if (saved.isError) return <ErrorBox error={saved.error} onRetry={() => void saved.refetch()} />
  if (run.isError) return <ErrorBox error={run.error} onRetry={() => void run.refetch()} />
  const value = draft ?? saved.data
  const chain = value.translate_chain ?? []
  const set = (patch: Partial<Stages>) => setDraft({ ...value, ...patch })
  const list = conns.data ?? []
  const ok = [...STEPS.map((s) => value[s]), reviewModel(value), ...chain, value.fallback ?? 'x:x'].every(complete)
  const level = (step: EffortStep) => effortOf(value, step, run.data.thinking)
  const setLevel = (step: EffortStep) => (to: Effort | null) => setDraft(withEffort(value, { [step]: to }))
  const editors = {
    session: [value.translate],
    editor: [reviewModel(value)],
    both: [value.translate, reviewModel(value)],
  }[review.data?.refine_mode ?? 'session']
  const editor = [...new Set(editors)].join(' + ')

  return (
    <Card title={t('models.title')}>
      <div className="space-y-4 text-sm">
        <p className="text-ink-muted">{t('models.hint')}</p>
        {STEPS.map((s) => (
          <ModelPicker
            key={s}
            label={t(`models.stage.${s}`)}
            value={value[s]}
            conns={list}
            onChange={(v) => set({ [s]: v })}
            effort={level(s)}
            onEffort={setLevel(s)}
          />
        ))}
        <div className="space-y-1">
          <p className="font-medium">{t('models.stage.refine')}</p>
          <div className="flex flex-wrap items-center gap-2">
            <EffortSelect who={t('models.stage.refine')} value={level('refine')} onChange={setLevel('refine')} />
            <span className="text-ink-muted">{t('models.refineModel', { model: editor })}</span>
          </div>
        </div>
        <div className="space-y-2">
          <p className="font-medium">{t('models.stage.review')}</p>
          <label className="flex items-center gap-2">
            <input
              type="checkbox"
              checked={value.review != null}
              onChange={(e) => set({ review: e.target.checked ? value.prescan_reduce : null })}
            />
            {t('models.ownReview')}
          </label>
          {value.review != null ? (
            <ModelPicker
              name={t('models.stage.review')}
              value={value.review}
              conns={list}
              onChange={(v) => set({ review: v })}
              effort={level('review')}
              onEffort={setLevel('review')}
            />
          ) : (
            <div className="flex flex-wrap items-center gap-2">
              <EffortSelect who={t('models.stage.review')} value={level('review')} onChange={setLevel('review')} />
              <span className="text-ink-muted">{t('models.sameAsReduce', { model: value.prescan_reduce })}</span>
            </div>
          )}
          <p className="text-ink-muted">{t('models.reviewHint')}</p>
        </div>
        <div className="space-y-2">
          <p className="font-medium">{t('models.chain')}</p>
          {chain.map((spec, i) => (
            <ModelPicker
              key={i}
              name={t('models.chainItem', { n: i + 1 })}
              value={spec}
              conns={list}
              onChange={(v) => setDraft(changeSpare(value, i, v))}
              onRemove={() => setDraft(changeSpare(value, i, null))}
              effort={spareEffort(value, spec)}
              follows={level('translate')}
              onEffort={(to) => setDraft(setSpareEffort(value, spec, to))}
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
              effort={value.effort?.fallback ?? null}
              follows={level('translate')}
              onEffort={(to) => setDraft(withEffort(value, { fallback: to }))}
              optional
            />
          )}
        </div>
        <p className="text-ink-muted">{t('effort.hint')}</p>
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
      </div>
    </Card>
  )
}

/** The four levels; with `follows`, also "as the translate step", which is null. */
function EffortSelect({
  who,
  value,
  follows,
  onChange,
}: {
  who: string
  value: Effort | null
  follows?: Effort
  onChange: (level: Effort | null) => void
}) {
  const { t } = useTranslation()
  return (
    <select
      aria-label={`${who} ${t('effort.label')}`}
      value={value ?? ''}
      onChange={(e) => onChange((e.target.value || null) as Effort | null)}
      className={FIELD}
    >
      {follows && <option value="">{t('effort.follow', { level: t(`effort.levels.${follows}`) })}</option>}
      {EFFORTS.map((l) => (
        <option key={l} value={l}>
          {t('effort.show', { level: t(`effort.levels.${l}`) })}
        </option>
      ))}
    </select>
  )
}

export function ModelPicker({
  label,
  name,
  value,
  conns,
  onChange,
  onRemove,
  effort = null,
  follows,
  onEffort,
  optional = false,
}: {
  label?: string // shown above the picker
  name?: string // for screen readers when there is no visible label (chain, fallback)
  value: string
  conns: Conn[]
  onChange: (spec: string) => void
  onRemove?: () => void
  effort?: Effort | null // null: `follows`
  follows?: Effort // the level of the translate step, for a model that may take over from it
  onEffort?: (level: Effort | null) => void // left out: no effort to pick here
  optional?: boolean // backup and refusal models: one that cannot run is skipped, not fatal
}) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const who = label ?? name ?? ''
  const [provider, model] = split(value)
  const conn = conns.find((c) => c.id === provider)
  const listable = canList(conn)
  const listed = useModelList(conn)
  const keyChangedAt = useKeyChangedAt(provider)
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
  const thinking = effort ?? follows ?? null
  const test = useMutation({
    mutationFn: async (body: Schemas['ProbeBody']) => {
      if (!(await confirm(t('models.testAsk', { model: body.model })))) return null
      return unwrap(await (await api()).POST('/api/v1/probe', { body }))
    },
  })
  const same = test.variables?.model === value && test.variables.thinking === thinking
  const tested = test.data && same && test.submittedAt >= keyChangedAt ? test.data : null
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
          className={`${FIELD} sm:max-w-60`}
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
        {onEffort && <EffortSelect who={who} value={effort} follows={follows} onChange={onEffort} />}
        <Button variant="ghost" onClick={() => test.mutate({ model: value, thinking })} disabled={!complete(value) || test.isPending}>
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
