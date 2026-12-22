import { screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { config, entry, health, history, mockApi, renderApp, type Routes_ } from '../../test/utils'

const entries = [
  entry({ entry_id: 'e1', run_id: 'r1', run_status: 'completed', file_count: 4, requirement: 'Calculator' }),
  entry({ entry_id: 'e2', run_id: 'r2', run_status: 'awaiting_approval', requirement: 'Todo site' }),
  entry({ entry_id: 'e3', run_id: 'r3', run_status: 'awaiting_approval', requirement: 'Library API' }),
  entry({ entry_id: 'e4', run_id: 'r4', run_status: 'failed', requirement: 'Chess' }),
]

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history(entries) },
  ...over,
})

describe('Dashboard', () => {
  it('is simple: the activity line, the current workflow and three actions, with no run history, metrics or system panels', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByText('2 plans waiting for your decision')).toBeInTheDocument()
    expect(screen.getByText('Current workflow')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Review approvals/ })).toHaveTextContent('2 plans waiting')
    expect(screen.getByRole('link', { name: /Browse generated files/ })).toHaveAttribute('href', '/files/r1')
    expect(screen.getByRole('link', { name: 'View Recent Runs' })).toHaveAttribute('href', '/history')
    for (const gone of ['Recent runs', 'System status', 'Agent team', 'Active jobs', 'Total runs']) expect(screen.queryByText(gone)).not.toBeInTheDocument()
    expect(screen.queryByRole('group', { name: 'Run summary' })).not.toBeInTheDocument()
  })

  it('shows a waiting-approvals badge in the navigation', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByLabelText('2 waiting')).toBeInTheDocument()
  })

  it('welcomes a new user with an empty state', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([]) } }))
    renderApp('/')
    expect(await screen.findByText('Your next engineering project starts here.')).toBeInTheDocument()
  })

  it('says so when the API cannot be reached', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch') }))
    renderApp('/')
    expect(await screen.findByText('Could not load your runs.')).toBeInTheDocument()
    expect((await screen.findAllByText('API unreachable')).length).toBeGreaterThan(0)
  })

  it('marks a read-only API', async () => {
    mockApi(base({ 'GET /api/v1/health': { body: health({ writes_enabled: false, read_only: true }) } }))
    renderApp('/')
    expect(await screen.findByText('API read-only')).toBeInTheDocument()
  })
})
