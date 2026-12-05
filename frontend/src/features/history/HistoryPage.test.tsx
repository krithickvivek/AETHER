import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { apiError, config, entry, health, history, mockApi, renderApp, run, type Routes_ } from '../../test/utils'

const entries = [
  entry({ entry_id: 'e1', run_id: 'r1', requirement: 'A command-line calculator', run_status: 'completed', file_count: 4 }),
  entry({ entry_id: 'e2', run_id: 'r2', requirement: 'A to-do website with login', run_status: 'awaiting_approval' }),
  entry({ entry_id: 'e3', run_id: 'r3', requirement: 'A chess game', run_status: 'failed' }),
]

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history(entries) },
  'GET /api/v1/history/e1': { body: run({ source: 'snapshot', status: 'completed' }) },
  ...over,
})

describe('History page', () => {
  it('lists saved plans with their statuses', async () => {
    mockApi(base())
    renderApp('/history')
    expect(await screen.findByText('A command-line calculator')).toBeInTheDocument()
    expect(screen.getByText('A to-do website with login')).toBeInTheDocument()
    const table = screen.getByRole('table')
    expect(within(table).getByText('Completed')).toBeInTheDocument()
    expect(within(table).getByText('Awaiting approval')).toBeInTheDocument()
    expect(within(table).getByText('Failed')).toBeInTheDocument()
  })

  it('filters by status', async () => {
    mockApi(base())
    renderApp('/history')
    await screen.findByText('A chess game')
    await userEvent.selectOptions(screen.getByLabelText('Filter by status'), 'failed')
    expect(screen.queryByText('A command-line calculator')).not.toBeInTheDocument()
    expect(screen.getByText('A chess game')).toBeInTheDocument()
  })

  it('opens a saved plan with its details and links', async () => {
    mockApi(base())
    renderApp('/history')
    await userEvent.click(await screen.findByText('A command-line calculator'))
    expect(await screen.findByText('Clarify the goal')).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'Files' }).map((link) => link.getAttribute('href'))).toContain('/files/r1')
  })

  it('does not clear anything until the user types DELETE, and then calls DELETE /history', async () => {
    const mock = mockApi(base({ 'DELETE /api/v1/history': { status: 204 } }))
    renderApp('/history')
    await userEvent.click(await screen.findByRole('button', { name: /Clear history/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Clear all history?' })
    expect(dialog).toHaveTextContent(/are not deleted/)
    const confirm = within(dialog).getByRole('button', { name: 'Clear history' })
    expect(confirm).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText(/Type DELETE/), 'delete')
    expect(confirm).toBeDisabled() // case matters: an explicit confirmation
    await userEvent.clear(within(dialog).getByLabelText(/Type DELETE/))
    await userEvent.type(within(dialog).getByLabelText(/Type DELETE/), 'DELETE')
    expect(mock.count('DELETE', '/api/v1/history')).toBe(0)
    await userEvent.click(confirm)
    expect(await screen.findByText(/History cleared/)).toBeInTheDocument()
    expect(mock.count('DELETE', '/api/v1/history')).toBe(1)
  })

  it('cancelling the dialog clears nothing', async () => {
    const mock = mockApi(base({ 'DELETE /api/v1/history': { status: 204 } }))
    renderApp('/history')
    await userEvent.click(await screen.findByRole('button', { name: /Clear history/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    expect(mock.count('DELETE', '/api/v1/history')).toBe(0)
  })

  it('reports a failed clear without pretending it worked', async () => {
    mockApi(base({ 'DELETE /api/v1/history': apiError(503, 'history_busy', 'The history is busy; it was not changed. Try again in a moment.') }))
    renderApp('/history')
    await userEvent.click(await screen.findByRole('button', { name: /Clear history/ }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/Type DELETE/), 'DELETE')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Clear history' }))
    expect(await screen.findByText(/history is busy/)).toBeInTheDocument()
    expect(screen.queryByText(/History cleared/)).not.toBeInTheDocument()
  })

  it('shows an empty history and disables clearing', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([]) } }))
    renderApp('/history')
    expect(await screen.findByText('The history is empty')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Clear history/ })).toBeDisabled()
  })

  it('shows a damaged history file as damaged, not as empty', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: { entries: [], file_state: 'damaged', max_entries: 25, problems: ['The file is not valid JSON.'] } } }))
    renderApp('/history')
    expect(await screen.findByText('The history file is damaged.')).toBeInTheDocument()
  })

  it('shows a load error with a retry', async () => {
    mockApi(base({ 'GET /api/v1/history': apiError(503, 'history_unavailable', 'The history file could not be read.') }))
    renderApp('/history')
    expect(await screen.findByText('Could not load the history.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry/ })).toBeInTheDocument()
  })
})
