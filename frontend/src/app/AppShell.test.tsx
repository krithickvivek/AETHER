import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { config, entry, health, history, mockApi, renderApp, type Routes_ } from '../test/utils'

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history([]) },
  ...over,
})

const LINKS = ['Dashboard', 'Orchestrator', 'Planning', 'Approvals', 'Execution', 'Projects', 'Files', 'History', 'Settings']

describe('Navigation shell', () => {
  it('has no sidebar footer: no API numbers, write mode or classic-interface link', async () => {
    mockApi(base())
    renderApp('/')
    const nav = await screen.findByRole('complementary', { name: 'Main navigation' })
    expect(within(nav).queryByText(/API v1|Writes enabled|Streamlit/)).not.toBeInTheDocument()
  })

  it('the side panel is open by default, can be closed and opened again, and remembers the choice', async () => {
    localStorage.removeItem('aether-sidebar')
    mockApi(base())
    const { unmount } = renderApp('/')
    const toggle = await screen.findByRole('button', { name: 'Close the side panel' })
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    await userEvent.click(toggle)
    expect(screen.getByRole('button', { name: 'Open the side panel' })).toHaveAttribute('aria-expanded', 'false')
    expect(localStorage.getItem('aether-sidebar')).toBe('closed')
    unmount()
    renderApp('/')
    await userEvent.click(await screen.findByRole('button', { name: 'Open the side panel' }))
    expect(localStorage.getItem('aether-sidebar')).toBe('open')
    expect(screen.getByRole('button', { name: 'Close the side panel' })).toBeInTheDocument()
  })

  it('has no menu button, only permanent links to every page', async () => {
    mockApi(base())
    renderApp('/')
    const nav = await screen.findByRole('complementary', { name: 'Main navigation' })
    expect(screen.queryByRole('button', { name: /menu/i })).not.toBeInTheDocument()
    for (const name of LINKS) expect(within(nav).getByRole('link', { name })).toBeInTheDocument()
  })

  it('every link reaches its page', async () => {
    mockApi(base())
    renderApp('/')
    const nav = await screen.findByRole('complementary', { name: 'Main navigation' })
    for (const name of LINKS) {
      await userEvent.click(within(nav).getByRole('link', { name }))
      expect(await screen.findByRole('heading', { name: name === 'Dashboard' ? 'Your engineering workspace' : name, level: 1 })).toBeInTheDocument()
    }
  })
})

describe('Dashboard activity line', () => {
  it('says plainly when nothing is running or waiting', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByText('Nothing is running and nothing is waiting.')).toBeInTheDocument()
  })

  it('says how many plans wait for a decision, from the API history', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([entry({ run_id: 'r2', run_status: 'awaiting_approval' }), entry({ entry_id: 'e9', run_id: 'r9', run_status: 'awaiting_approval' })]) } }))
    renderApp('/')
    expect(await screen.findByText('2 plans waiting for your decision')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Review and decide' })).toHaveAttribute('href', '/approvals')
  })

  it('says a run is in progress when the saved history says so', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([entry({ run_id: 'r5', run_status: 'running', requirement: 'Chess engine' })]) } }))
    renderApp('/')
    expect(await screen.findByText('Working')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Watch progress' })).toHaveAttribute('href', '/execution/r5')
  })
})
