// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { I18nextProvider } from 'react-i18next'
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import { useConfirm } from '../lib/ui/confirm'
import { ConfirmProvider } from './ConfirmProvider'

beforeAll(() => {
  if (!HTMLDialogElement.prototype.showModal) {
    HTMLDialogElement.prototype.showModal = function showModal() {
      this.setAttribute('open', '')
    }
  }
  if (!HTMLDialogElement.prototype.close) {
    HTMLDialogElement.prototype.close = function close() {
      this.removeAttribute('open')
    }
  }
})

function Harness({ save, leaving }: { save?: (usd: number) => Promise<void>; leaving?: boolean }) {
  const confirm = useConfirm()
  const [result, setResult] = useState('idle')
  return (
    <div>
      <button
        type="button"
        onClick={() =>
          void confirm(
            'Proceed?',
            { budget: save && { usd: 2, save }, leaving },
          ).then((ok) => setResult(ok ? 'yes' : 'no'))
        }
      >
        Ask
      </button>
      <span data-testid="result">{result}</span>
    </div>
  )
}

describe('ConfirmProvider', () => {
  afterEach(() => {
    cleanup()
  })

  it('resolves true on confirm, false on cancel, and validates budget input', async () => {
    const save = vi.fn(async () => {})
    render(
      <I18nextProvider i18n={i18n}>
        <ConfirmProvider>
          <Harness save={save} />
        </ConfirmProvider>
      </I18nextProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    expect(screen.getByText('Proceed?')).toBeVisible()

    // Invalid budget keeps dialog open with an alert.
    const budgetInput = screen.getByRole('textbox', { name: i18n.t('budget.field') })
    fireEvent.change(budgetInput, { target: { value: 'abc' } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    expect(screen.getByRole('alert')).toHaveTextContent(i18n.t('budget.invalid'))
    expect(save).not.toHaveBeenCalled()

    // Valid budget saves and resolves true.
    fireEvent.change(budgetInput, { target: { value: '5' } })
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('yes'))
    expect(save).toHaveBeenCalledWith(5)

    // Cancel resolves false.
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.cancel') }))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('no'))
  })

  it.each(['popstate', 'hashchange'])('drops a question about the page being left (%s)', async (event) => {
    render(
      <I18nextProvider i18n={i18n}>
        <ConfirmProvider>
          <Harness />
        </ConfirmProvider>
      </I18nextProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    fireEvent(window, new Event(event))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('no'))
  })

  // Back asks "leave without saving?" from inside its own popstate event, and the router then
  // moves the history back: neither may answer the question for the user.
  it.each(['popstate', 'hashchange'])('keeps a question about leaving itself (%s)', async (event) => {
    render(
      <I18nextProvider i18n={i18n}>
        <ConfirmProvider>
          <Harness leaving />
        </ConfirmProvider>
      </I18nextProvider>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }))
    fireEvent(window, new Event(event))
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.getByTestId('result')).toHaveTextContent('idle')
    fireEvent.click(screen.getByRole('button', { name: i18n.t('common.confirm') }))
    await waitFor(() => expect(screen.getByTestId('result')).toHaveTextContent('yes'))
  })
})
