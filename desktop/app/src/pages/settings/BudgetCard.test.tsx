// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import i18n from '../../i18n'
import { BudgetCard } from './BudgetCard'

const calls: { method: string; url: string; body: unknown }[] = []
let budget: number | null = 5

vi.mock('../../lib/desktop/sidecar', () => ({
  sidecar: async () => ({ base: 'http://127.0.0.1:1', token: 't' }),
}))

beforeEach(async () => {
  await i18n.changeLanguage('en')
  calls.length = 0
  budget = 5
  vi.stubGlobal('fetch', async (req: Request) => {
    const url = new URL(req.url)
    const path = url.pathname.replace('/api/v1', '')
    const body = req.method === 'GET' ? null : await req.clone().json().catch(() => null)
    calls.push({ method: req.method, url: path, body })
    let out: unknown
    if (path === '/settings/budget') {
      if (req.method === 'PUT') {
        budget = (body as { budget_usd: number | null }).budget_usd
        out = { budget_usd: budget }
      } else {
        out = budget === null ? null : { budget_usd: budget }
      }
    }
    return new Response(JSON.stringify(out ?? { detail: 'nf' }), {
      status: out === undefined ? 404 : 200,
      headers: { 'content-type': 'application/json' },
    })
  })
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

function show() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <I18nextProvider i18n={i18n}>
        <BudgetCard />
      </I18nextProvider>
    </QueryClientProvider>,
  )
}

describe('BudgetCard', () => {
  it('turns the spending cap off and on and saves a new amount', async () => {
    show()
    const toggle = await screen.findByRole('checkbox', { name: i18n.t('budget.enable') })
    const field = screen.getByLabelText(i18n.t('budget.field'))
    expect(toggle).toBeChecked()
    expect(field).toHaveValue('5')

    fireEvent.click(toggle)
    await waitFor(() => expect(calls).toContainEqual({ method: 'PUT', url: '/settings/budget', body: { budget_usd: null } }))
    expect(toggle).not.toBeChecked()
    expect(screen.queryByLabelText(i18n.t('budget.field'))).toBeNull()
    expect(screen.getByText(i18n.t('budget.off'))).toBeVisible()
    await waitFor(() => expect(toggle).toBeEnabled())

    fireEvent.click(toggle)
    await waitFor(() => expect(calls).toContainEqual({ method: 'PUT', url: '/settings/budget', body: { budget_usd: 5 } }))
    expect(toggle).toBeChecked()
    await waitFor(() => expect(toggle).toBeEnabled())
    const reopened = await screen.findByLabelText(i18n.t('budget.field'))
    fireEvent.change(reopened, { target: { value: '2.5' } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('budget.save') }))
    await waitFor(() => expect(calls).toContainEqual({ method: 'PUT', url: '/settings/budget', body: { budget_usd: 2.5 } }))
    expect(screen.getByRole('button', { name: i18n.t('budget.save') })).toBeDisabled()
  })

  it('refuses an invalid amount without saving it', async () => {
    show()
    const field = await screen.findByLabelText(i18n.t('budget.field'))
    const save = screen.getByRole('button', { name: i18n.t('budget.save') })
    fireEvent.change(field, { target: { value: '0' } })
    expect(screen.getByText(i18n.t('budget.invalid'))).toBeVisible()
    expect(save).toBeDisabled()
    expect(calls.some((c) => c.method === 'PUT')).toBe(false)
  })
})
