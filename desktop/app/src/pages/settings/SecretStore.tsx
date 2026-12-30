import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { api, unwrap } from '../../api/client'
import { LINK } from '../../components/IssueTools'
import { Badge, BOX, Button, Card, ErrorBox, Loading } from '../../components/ui'
import { MIN_NEW_PASSWORD, newPasswordProblem, recommendedStore, STORE_CHOICES, storeNeeds, type StoreChoice } from '../../lib/ui/secretStore'
import { useSecretStore } from './useConnections'

/** Where keys are kept: one line while nothing needs doing, the whole choice when asked for or
 *  when this computer has no keyring. */
export function SecretStore() {
  const { t } = useTranslation()
  const qc = useQueryClient()
  const [password, setPassword] = useState('')
  const [again, setAgain] = useState('')
  const [picked, setPicked] = useState<StoreChoice | null>(null)
  const [changing, setChanging] = useState(false)
  const store = useSecretStore()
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
  const needs = storeNeeds(s)
  if (!needs && !changing) {
    return (
      <div className="px-1 text-sm text-ink-muted">
        <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>{t(s.choice ? 'settings.storeChoice' : 'settings.storeDefault', { choice: t(`settings.choices.${s.choice ?? 'keyring'}`) })}</span>
          <button type="button" className={LINK} onClick={() => setChanging(true)}>
            {t('settings.changeStore')}
          </button>
          {s.choice === 'vault' && s.open && (
            <button type="button" className={LINK} onClick={() => lock.mutate()}>
              {t('settings.lock')}
            </button>
          )}
        </p>
        {lock.isError && <ErrorBox error={lock.error} />}
      </div>
    )
  }
  const choosing = needs === 'choose' || changing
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
        {s.locked && !changing && (
          <Button variant="ghost" onClick={() => setChanging(true)}>
            {t('settings.changeStore')}
          </Button>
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
        {[setup, unlock].map((m, i) => m.isError && <ErrorBox key={i} error={m.error} />)}
      </div>
    </Card>
  )
}
