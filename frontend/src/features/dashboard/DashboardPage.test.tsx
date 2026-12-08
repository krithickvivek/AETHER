import { screen, within } from '@testing-library/react'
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
  it('summarises runs by the status the API reports', async () => {
    mockApi(base())
    renderApp('/')
    const summary = await screen.findByRole('group', { name: 'Run summary' })
    await vi.waitFor(() => expect(within(summary).getByText('4')).toBeInTheDocument())
    const items = Array.from(summary.children).map((child) => child.textContent)
    expect(items).toEqual(['Total runs4', 'In progress0', 'Completed1', 'Awaiting approval2', 'Needs attention1'])
  })

  it('shows recent runs, system status and quick actions', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByText('Todo site')).toBeInTheDocument()
    expect(screen.getByText('Recent runs')).toBeInTheDocument()
    expect(await screen.findByText('v1 · writes enabled')).toBeInTheDocument()
    expect(screen.getByText('~/AETHER-projects')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Review approvals/ })).toHaveTextContent('2 plans waiting')
    expect(screen.getByRole('link', { name: /Browse generated files/ })).toHaveAttribute('href', '/files/r1')
  })

  it('shows a waiting-approvals badge in the navigation', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByLabelText('2 waiting')).toBeInTheDocument()
  })

  it('welcomes a new user with an empty state', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([]) } }))
    renderApp('/')
    expect(await screen.findByText('No runs yet')).toBeInTheDocument()
    expect(screen.getByText('No jobs started in this session')).toBeInTheDocument()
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
