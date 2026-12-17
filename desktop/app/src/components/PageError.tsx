// A page that crashed while rendering: shown inside the shell, so the sidebar still works and the
// user can retry, go back to the bookshelf or reload, instead of a dead red screen.
import { useRouter, type ErrorComponentProps } from '@tanstack/react-router'
import { useTranslation } from 'react-i18next'
import { Button } from './ui'

export function PageError({ error, reset }: ErrorComponentProps) {
  const { t } = useTranslation()
  const router = useRouter()
  return (
    <div role="alert" className="mx-auto max-w-xl space-y-4 p-8">
      <h1 className="text-heading">{t('crash.title')}</h1>
      <p className="text-sm text-ink-muted">{t('crash.body')}</p>
      <pre className="overflow-x-auto rounded-[10px] bg-paper-sunk p-3 text-xs whitespace-pre-wrap text-rust">
        {error instanceof Error ? error.message : String(error)}
      </pre>
      <div className="flex flex-wrap gap-2">
        <Button
          onClick={() => {
            reset()
            void router.invalidate()
          }}
        >
          {t('common.retry')}
        </Button>
        <Button variant="ghost" onClick={() => void router.navigate({ to: '/' })}>
          {t('crash.home')}
        </Button>
        <Button variant="quiet" onClick={() => window.location.reload()}>
          {t('crash.reload')}
        </Button>
      </div>
    </div>
  )
}
