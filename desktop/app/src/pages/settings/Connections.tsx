// AI connections grouped like the catalog (llm/catalog.py): official APIs, gateways, the user's
// own providers, local servers, plans. Keys are write-only; custom providers can be added here.
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap, type Schemas } from '../../api/client'
import { ChevronDownIcon } from '../../components/icons'
import { ProviderIcon } from '../../components/ProviderIcon'
import { Badge, BOX, Button, Card, ErrorBox, Loading } from '../../components/ui'
import { useConfirm } from '../../lib/ui/confirm'
import { allStepsOn, allStepsTo } from '../../lib/jobs/stages'
import { inDesktop } from '../../lib/desktop/desktop'
import { errorText } from '../../lib/text/errors'
import { canList, GROUPS, useConnections, useKeyChanged, useModelList } from './useConnections'

type Conn = Schemas['ConnectionView']

const FIELD = BOX
const SAFETY_TONE: Record<string, 'green' | 'amber' | 'red'> = {
  official: 'green',
  conditional: 'amber',
  blocked: 'red',
}
// Ready = usable now; local servers are always "ready", so they do not open their group.
const inUse = (c: Conn) => c.status === 'ready' && c.kind !== 'local'

export function Connections() {
  const { t } = useTranslation()
  const list = useConnections()
  const [adding, setAdding] = useState(false)
  return (
    <Card
      title={t('settings.connections')}
      actions={
        !adding && (
          <Button variant="ghost" onClick={() => setAdding(true)}>
            {t('providers.add')}
          </Button>
        )
      }
    >
      <p className="mb-2 text-sm text-ink-muted">{t('providers.hint')}</p>
      {adding && <ProviderForm onDone={() => setAdding(false)} />}
      {list.isPending && <Loading />}
      {list.isError && <ErrorBox error={list.error} onRetry={() => void list.refetch()} />}
      {GROUPS.map((g) => {
        const all = list.data ?? []
        const items = all.filter((c) => c.group === g)
        if (!items.length) return null
        // No API key anywhere yet (an installed agent CLI does not count): open the vendor
        // APIs, where the first key goes.
        const fresh = g === 'official' && !all.some((c) => c.kind === 'api_key' && c.status === 'ready')
        return (
          <Group
            key={g}
            title={t(`providers.group.${g}`)}
            count={t('providers.readyCount', { ready: items.filter(inUse).length, total: items.length })}
            open={g === 'custom' || fresh || items.some(inUse)}
          >
            {items.map((c) => (
              <ConnectionRow key={c.id} c={c} />
            ))}
          </Group>
        )
      })}
    </Card>
  )
}

function Group({ title, count, open, children }: { title: string; count: string; open: boolean; children: ReactNode }) {
  // Groups with nothing set up start closed, so the page opens on what is in use.
  const [shown, setShown] = useState(open)
  return (
    <div className="border-t border-line">
      <button
        type="button"
        aria-expanded={shown}
        onClick={() => setShown(!shown)}
        className="flex min-h-11 w-full items-center justify-between py-2 text-left text-sm font-medium"
      >
        <span>{title}</span>
        <span className="flex items-center gap-2 font-normal text-ink-muted">
          <span>{count}</span>
          <ChevronDownIcon className={`size-4 transition-transform duration-150 ${shown ? 'rotate-180' : ''}`} />
        </span>
      </button>
      {shown && <ul className="divide-y divide-line pb-2">{children}</ul>}
    </div>
  )
}

/** A link out. The desktop shell has no browser opener: the sidecar opens it in the user's
 * browser, and only if that fails is the link copied instead. */
export function OutLink({ href, children }: { href: string; children: ReactNode }) {
  const { t } = useTranslation()
  const [copied, setCopied] = useState(false)
  const cls = 'font-medium text-moss underline underline-offset-4'
  if (!inDesktop())
    return (
      <a href={href} target="_blank" rel="noreferrer noopener" className={cls}>
        {children}
      </a>
    )
  const open = async () => {
    try {
      const r = await (await api()).POST('/api/v1/open-link', { body: { url: href } })
      if (r.response.ok) return
    } catch {
      // the sidecar did not answer: copy instead
    }
    await navigator.clipboard.writeText(href)
    setCopied(true)
  }
  return (
    <button type="button" title={href} className={cls} onClick={() => void open()}>
      {copied ? t('providers.copied') : children}
    </button>
  )
}

function ConnectionRow({ c }: { c: Conn }) {
  const { t } = useTranslation()
  const confirm = useConfirm()
  const [value, setValue] = useState('')
  const [editing, setEditing] = useState(false)
  // A key saved here is tried at once, also when no step uses this provider: a wrong one would
  // otherwise only show when a job stops on it.
  const [check, setCheck] = useState(false)
  const checked = useModelList(c, check)
  const keyChanged = useKeyChanged(c.id)
  const refresh = () => {
    setValue('') // the key is write-only: never kept in the page once sent
    keyChanged()
  }
  const path = { params: { path: { conn_id: c.id } } }
  const save = useMutation({
    mutationFn: async () =>
      unwrap(await (await api()).PUT('/api/v1/connections/{conn_id}/secret', { ...path, body: { value } })),
    onSuccess: () => {
      setCheck(true)
      refresh()
    },
  })
  const [open, setOpen] = useState(false)
  // Same query as the Secret store card above: a key pasted before a store is chosen (or while
  // the vault is locked) has nowhere to go, so the field says what to do first.
  const store = useQuery({
    queryKey: ['secrets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/secrets')),
  })
  const storeFirst = !store.data ? null : !store.data.choice ? 'storeFirst' : store.data.locked ? 'unlockFirst' : null
  const removeKey = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('settings.removeKeyAsk', { name: c.label })))) return
      unwrap(await (await api()).DELETE('/api/v1/connections/{conn_id}/secret', path))
      refresh()
    },
  })
  const drop = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('providers.deleteAsk', { name: c.label })))) return
      unwrap(await (await api()).DELETE('/api/v1/providers/{name}', { params: { path: { name: c.id } } }))
      refresh()
    },
  })
  const secret = c.secret
  // One line per provider: what it is and whether its key is set; the rest opens on demand.
  const summary = secret
    ? secret.configured
      ? t('settings.keySummary', {
          last4: secret.last4 ?? '••••',
          source: t(`settings.sources.${secret.source}`, { defaultValue: secret.source }),
        })
      : t('settings.missing')
    : t(`settings.status.${c.status}`, { defaultValue: c.status })
  const toggle = secret ? (secret.configured ? t('settings.changeKey') : t('settings.addKey')) : t('providers.details')
  return (
    <li className="py-2 text-sm">
      <div className="flex items-center gap-3">
        <ProviderIcon id={c.id} label={c.label} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">{c.label}</span>
            {c.safety !== 'official' && (
              <Badge tone={SAFETY_TONE[c.safety] ?? 'amber'}>
                {t(`settings.safety.${c.safety}`, { defaultValue: c.safety })}
              </Badge>
            )}
          </div>
          <p className={`truncate text-xs ${c.status === 'ready' ? 'text-moss' : 'text-ink-muted'}`}>{summary}</p>
        </div>
        <Button variant="ghost" size="sm" aria-expanded={open} aria-label={`${toggle} ${c.label}`} onClick={() => setOpen(!open)}>
          {toggle}
        </Button>
      </div>
      {open && (
        <div className="mt-3 space-y-2 pl-11">
          {c.note && <p className="text-ink-muted">{c.note}</p>}
          {c.custom && c.base_url && <p className="font-mono text-xs text-ink-muted">{c.base_url}</p>}
          {(c.key_url || c.docs_url || c.custom) && (
            <p className="flex flex-wrap items-center gap-x-4 gap-y-2">
              {c.key_url && <OutLink href={c.key_url}>{t('providers.keyLink')}</OutLink>}
              {c.docs_url && <OutLink href={c.docs_url}>{t('providers.docsLink')}</OutLink>}
              {c.custom && (
                <>
                  <Button variant="ghost" size="sm" onClick={() => setEditing(!editing)}>
                    {t('providers.edit')}
                  </Button>
                  <Button variant="danger" size="sm" onClick={() => drop.mutate()} disabled={drop.isPending}>
                    {t('providers.delete')}
                  </Button>
                </>
              )}
            </p>
          )}
          {editing && <ProviderForm current={c} onDone={() => setEditing(false)} />}
          {c.id === 'chatgpt' && <ChatGptSignIn c={c} storeFirst={storeFirst} />}
          {secret && (
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="password"
                autoComplete="off"
                aria-label={`${t('settings.secret')} ${c.label}`}
                placeholder={t('settings.keyPlaceholder')}
                value={value}
                onChange={(e) => setValue(e.target.value)}
                disabled={storeFirst !== null}
                className={`min-w-56 flex-1 ${FIELD}`}
              />
              <Button size="sm" onClick={() => save.mutate()} disabled={!value || save.isPending || storeFirst !== null}>
                {t('settings.setKey')}
              </Button>
              {secret.configured && secret.source === 'store' && (
                <Button variant="danger" size="sm" onClick={() => removeKey.mutate()} disabled={removeKey.isPending}>
                  {t('settings.removeKey')}
                </Button>
              )}
            </div>
          )}
          {secret && storeFirst && <p className="text-xs text-ink-muted">{t(`settings.${storeFirst}`)}</p>}
          {/* A key from outside the app's store can only be removed where it lives. */}
          {secret?.configured && secret.source !== 'store' && (
            <p className="text-xs text-ink-muted">{t(`settings.keyFrom.${secret.source}`, { name: secret.name, defaultValue: '' })}</p>
          )}
        </div>
      )}
      {check && c.status === 'ready' && (
        <p role="status" className={`mt-2 pl-11 text-xs ${checked.data?.problem && !checked.isFetching ? 'text-rust' : 'text-ink-muted'}`}>
          {!canList(c)
            ? t('settings.keyUnchecked')
            : checked.isFetching
              ? t('settings.keyChecking')
              : checked.data?.problem || (checked.data && t('models.fetched', { count: checked.data.models.length }))}
        </p>
      )}
      {check && checked.isError && <ErrorBox error={checked.error} />}
      {c.status === 'ready' && <UseEverywhere c={c} />}
      {[save, removeKey, drop].map((m, i) => m.isError && <ErrorBox key={i} error={m.error} />)}
    </li>
  )
}

/** A key saved for a provider the steps do not use yet: one click points every step at it
 * (its first suggested model), instead of the page still saying "no AI connected". */
function UseEverywhere({ c }: { c: Conn }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const stages = useQuery({
    queryKey: ['stage-models'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/stage-models')),
  })
  const model = c.suggested_models[0]
  const use = useMutation({
    mutationFn: async () => {
      if (!stages.data || !model) return
      const body = allStepsTo(stages.data, c.id, model)
      qc.setQueryData(['stage-models'], unwrap(await (await api()).PUT('/api/v1/stage-models', { body })))
      void qc.invalidateQueries({ queryKey: ['connections'] })
    },
  })
  if (!model || !stages.data || allStepsOn(stages.data, c.id)) return null
  return (
    <div className="mt-2 pl-11">
      <Button size="sm" variant="ghost" onClick={() => use.mutate()} disabled={use.isPending}>
        {t('providers.useEverywhere', { model })}
      </Button>
      {use.isError && <ErrorBox error={use.error} />}
    </div>
  )
}

/** Sign in with ChatGPT (experimental, ADR-0009): the sidecar opens the browser and waits
 * for the callback; the page polls until it ends, and shows the link in case no browser opened. */
function ChatGptSignIn({ c, storeFirst }: { c: Conn; storeFirst: string | null }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const confirm = useConfirm()
  const key = ['chatgpt-sign-in']
  const sign = useQuery({
    queryKey: key,
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/chatgpt/sign-in')),
    refetchInterval: (q) => (q.state.data?.state === 'waiting' ? 1000 : false),
  })
  const s = sign.data
  const waiting = s?.state === 'waiting'
  // A sign-in that ended changed the connection's status (and which models it lists).
  useEffect(() => {
    if (s?.state === 'done') void qc.invalidateQueries({ queryKey: ['connections'] })
  }, [s?.state, qc])
  const start = useMutation({
    mutationFn: async () => unwrap(await (await api()).POST('/api/v1/chatgpt/sign-in')),
    onSuccess: (d) => qc.setQueryData(key, d),
  })
  const out = useMutation({
    mutationFn: async () => {
      if (!(await confirm(t('chatgpt.signOutAsk')))) return
      qc.setQueryData(key, unwrap(await (await api()).DELETE('/api/v1/chatgpt/sign-in')))
      void qc.invalidateQueries({ queryKey: ['connections'] })
    },
  })
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        {/* Signed in can still mean a dead session (a run asked to sign in again): offer both. */}
        <Button
          size="sm"
          variant={c.status === 'ready' ? 'ghost' : undefined}
          onClick={() => start.mutate()}
          disabled={waiting || start.isPending || storeFirst !== null}
        >
          {waiting || start.isPending
            ? t('chatgpt.waiting')
            : c.status === 'ready'
              ? t('chatgpt.signInAgain')
              : t('chatgpt.signIn')}
        </Button>
        {c.status === 'ready' && (
          <Button variant="danger" size="sm" onClick={() => out.mutate()} disabled={out.isPending}>
            {t('chatgpt.signOut')}
          </Button>
        )}
        <Badge tone="amber">{t('chatgpt.experimental')}</Badge>
      </div>
      <p className="text-xs text-ink-muted">{t('chatgpt.experimentalNote')}</p>
      {storeFirst && c.status !== 'ready' && <p className="text-xs text-ink-muted">{t(`settings.${storeFirst}`)}</p>}
      {waiting && s.url && (
        <p className="text-xs text-ink-muted">
          {t('chatgpt.noBrowser')} <OutLink href={s.url}>{t('chatgpt.openLink')}</OutLink>
        </p>
      )}
      {s?.state === 'failed' && (
        <p role="alert" className="text-xs text-rust">
          {errorText(s.code, s.params, s.detail)}
        </p>
      )}
      {[start, out].map((m, i) => m.isError && <ErrorBox key={i} error={m.error} />)}
    </div>
  )
}

/** Add (no ``current``) or edit a custom OpenAI-compatible provider. */
function ProviderForm({ current, onDone }: { current?: Conn; onDone: () => void }) {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [name, setName] = useState(current?.id ?? '')
  const [baseUrl, setBaseUrl] = useState(current?.base_url ?? '')
  const [requiresKey, setRequiresKey] = useState(current ? current.secret != null : true)
  // PUT is an upsert: adding under a taken name would replace that provider and drop its key.
  const conns = useConnections()
  const taken = !current && (conns.data ?? []).some((c) => c.id === name)
  const save = useMutation({
    mutationFn: async () =>
      unwrap(
        await (await api()).PUT('/api/v1/providers/{name}', {
          params: { path: { name } },
          body: { base_url: baseUrl.trim(), requires_key: requiresKey },
        }),
      ),
    onSuccess: async () => {
      // A first load still running was asked before this save, and invalidating alone would
      // wait for it instead of asking again: cancel it.
      await qc.cancelQueries({ queryKey: ['connections'] })
      void qc.invalidateQueries({ queryKey: ['connections'] })
      onDone()
    },
  })
  return (
    <div className="my-3 space-y-3 rounded-[10px] border border-line bg-paper p-4 text-sm">
      <p className="text-ink-muted">{t('providers.formHint')}</p>
      <div className="flex flex-wrap gap-2">
        <input
          aria-label={t('providers.name')}
          placeholder={t('providers.name')}
          value={name}
          disabled={current != null}
          onChange={(e) => setName(e.target.value.toLowerCase())}
          className={`w-48 ${FIELD}`}
        />
        <input
          aria-label={t('providers.baseUrl')}
          placeholder="https://api.example.com/v1"
          value={baseUrl}
          onChange={(e) => setBaseUrl(e.target.value)}
          className={`min-w-72 flex-1 ${FIELD}`}
        />
      </div>
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={requiresKey} onChange={(e) => setRequiresKey(e.target.checked)} />
        {t('providers.requiresKey')}
      </label>
      <div className="flex gap-2">
        <Button onClick={() => save.mutate()} disabled={!name || taken || !baseUrl.trim() || save.isPending}>
          {t('providers.save')}
        </Button>
        <Button variant="ghost" onClick={onDone}>
          {t('providers.cancel')}
        </Button>
      </div>
      {taken && <p className="text-rust">{t('providers.nameTaken')}</p>}
      {save.isError && <ErrorBox error={save.error} />}
    </div>
  )
}
