// @vitest-environment happy-dom
import '@testing-library/jest-dom/vitest'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import i18n from '../i18n'
import type { Schemas } from '../api/client'
import { ConfirmContext, type Ask } from '../lib/ui/confirm'
import { ResetDialog } from './ResetDialog'

const PREVIEW: Schemas['ResetPreview'] = {
  lines: 40,
  hand_edits: 3,
  notebooks: [{ series_id: 1, series_name: 'Lantern Days', characters: 4, pairs: 2, terms: 5, volumes: 2 }],
  spent_usd: 0.5,
}
let sent: Schemas['ResetAsk'][] = []
let backup: string | null = null
let more = 0 // lines edited by hand in another window after the first count

vi.mock('../api/client', async (real) => ({
  ...(await real<typeof import('../api/client')>()),
  api: async () => ({
    POST: async (path: string, { body }: { body: Schemas['ResetAsk'] }) => {
      if (path.endsWith('/preview')) return { data: { ...PREVIEW, hand_edits: PREVIEW.hand_edits + (sent.length ? more : 0) }, response: new Response() }
      sent.push(body)
      if (body.hand_edits && body.hand_edits_seen !== PREVIEW.hand_edits + more) {
        return { error: { detail: 'x', code: 'reset_changed' }, response: new Response(null, { status: 409 }) }
      }
      return { data: { lines: 40, hand_edits: 0, backup }, response: new Response() }
    },
  }),
}))

const box = (name: RegExp) => screen.getByRole('checkbox', { name })
const press = async (name: string) => {
  fireEvent.click(screen.getByRole('button', { name }))
  await waitFor(() => expect(document.querySelector('[aria-busy]')).toBeNull()) // the answer is in
}

async function dialog(props: { chapters?: number[] } = {}, answer = true) {
  const confirm = vi.fn<Ask>(async () => answer)
  const onClose = vi.fn()
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ConfirmContext.Provider value={confirm}>
        <ResetDialog title="Reset it" volumes={[7]} onClose={onClose} {...props} />
      </ConfirmContext.Provider>
    </QueryClientProvider>,
  )
  await waitFor(() => expect(screen.getByRole('button', { name: 'Reset' })).toBeEnabled()) // counted
  return { confirm, onClose }
}

beforeEach(() => {
  sent = []
  backup = null
  more = 0
  void i18n.changeLanguage('en')
})
afterEach(cleanup)

it('takes only the translation unless more is ticked', async () => {
  const { confirm, onClose } = await dialog()
  await press('Reset')
  expect(sent).toEqual([{ volume_ids: [7], chapter_ids: null, translations: true, notebook: false, hand_edits: false, hand_edits_seen: null }])
  expect(confirm).not.toHaveBeenCalled()
  expect(onClose).toHaveBeenCalled()
})

it('asks again, with the number, before lines edited by hand go', async () => {
  const { confirm, onClose } = await dialog({}, false)
  fireEvent.click(box(/edited by hand/))
  await press('Reset')
  expect(confirm.mock.calls[0][0]).toContain('(3)')
  expect(sent).toEqual([])
  expect(onClose).not.toHaveBeenCalled()
})

it('names the new number when more was edited by hand meanwhile', async () => {
  more = 2
  const { confirm, onClose } = await dialog()
  fireEvent.click(box(/edited by hand/))
  await press('Reset')
  expect(sent[0].hand_edits_seen).toBe(3)
  expect(onClose).not.toHaveBeenCalled()
  await waitFor(() => expect(box(/edited by hand/)).toHaveAccessibleName(/5/))
  await press('Reset')
  expect(confirm.mock.calls[1][0]).toContain('(5)')
  expect(onClose).toHaveBeenCalled()
})

it('says where the copy of the data is', async () => {
  backup = '/data/backups/before-reset.db'
  const { onClose } = await dialog()
  fireEvent.click(box(/edited by hand/))
  await press('Reset')
  expect(sent[0].hand_edits).toBe(true)
  await waitFor(() => expect(screen.getByText('/data/backups/before-reset.db')).toBeVisible()) // a new dialog opens
  expect(onClose).not.toHaveBeenCalled()
  await press('Close')
  expect(onClose).toHaveBeenCalled()
})

it('never sends hand edits with a reset of the notebook alone', async () => {
  await dialog()
  fireEvent.click(box(/edited by hand/))
  fireEvent.click(box(/^Translation/))
  expect(screen.getByRole('button', { name: 'Reset' })).toBeDisabled()
  fireEvent.click(box(/Notebook of the series/))
  await press('Reset')
  expect(sent).toEqual([{ volume_ids: [7], chapter_ids: null, translations: false, notebook: true, hand_edits: false, hand_edits_seen: null }])
})

it('offers no notebook for chapters', async () => {
  await dialog({ chapters: [1, 2] })
  expect(screen.queryByRole('checkbox', { name: /Notebook/ })).toBeNull()
  await press('Reset')
  expect(sent[0].chapter_ids).toEqual([1, 2])
})
