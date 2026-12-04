import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { HistoryEntry } from '../api/types'
import { checkpoint, config, entry, fileContent, fileList, health, history, job, mockApi, renderApp, run, type Routes_ } from '../test/utils'

/** A tiny stateful stand-in for the API, so one test can walk a whole run across the pages. */
function statefulApi() {
  const state = { stage: 'none' as 'none' | 'planned' | 'approved' | 'done', history: [] as HistoryEntry[] }
  const files = fileList()
  const currentRun = () => {
    if (state.stage === 'done') {
      return run({
        status: 'completed', files: files.files, actions: { can_approve: false, can_reject: false, can_override: false, disabled_reason: 'Already decided.' },
        progress: [
          { title: 'Requirement', status: 'done', detail: '' }, { title: 'Plan', status: 'done', detail: '' },
          { title: 'Approval', status: 'done', detail: 'Approved' }, { title: 'Generated files', status: 'done', detail: '2 files' },
        ],
      })
    }
    return run()
  }
  const routes: Routes_ = {
    'GET /api/v1/health': { body: health() },
    'GET /api/v1/config': { body: config() },
    'GET /api/v1/history': () => ({ body: history(state.history) }),
    'POST /api/v1/runs': () => {
      state.stage = 'planned'
      state.history = [entry({ run_id: 'r1', run_status: 'awaiting_approval' })]
      return { status: 202, body: { run_id: 'r1', job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1', run_url: '/api/v1/runs/r1', instance_id: 'abc' } }
    },
    'GET /api/v1/jobs/j1': () => ({ body: job() }),
    'GET /api/v1/jobs/j2': () => ({ body: job({ job_id: 'j2', kind: 'approve', result: { run_status: 'completed', ok: true, ai_generated: false, fallback_reason: null, files_count: 2, warnings: [] } }) }),
    'GET /api/v1/runs/r1': () => ({ body: currentRun() }),
    'GET /api/v1/runs/r1/checkpoint': () => ({ body: checkpoint() }),
    'POST /api/v1/runs/r1/approve': () => {
      state.stage = 'done'
      state.history = [entry({ run_id: 'r1', run_status: 'completed', file_count: 2 })]
      return { status: 202, body: { run: currentRun(), job: { job_id: 'j2', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j2' }, instance_id: 'abc' } }
    },
    'GET /api/v1/runs/r1/files': () => ({ body: files }),
    'GET /api/v1/runs/r1/files/content': () => ({ body: fileContent() }),
    'DELETE /api/v1/history': () => { state.history = []; return { status: 204 } },
  }
  return { routes, state }
}

/** Make every POST take 100 ms, so a second click arrives while the first request is still in flight. */
function slowPosts() {
  const fast = globalThis.fetch
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if ((init?.method ?? 'GET').toUpperCase() === 'POST') await new Promise((resolve) => setTimeout(resolve, 100))
    return fast(input, init)
  }))
}

describe('Whole workflow across pages (jsdom, mocked API: not a browser test)', () => {
  it('requirement -> plan -> approve -> generated files -> history -> clear history', async () => {
    const { routes, state } = statefulApi()
    const mock = mockApi(routes)
    renderApp('/planning')

    await userEvent.type(await screen.findByLabelText('What should be built?'), 'A command-line calculator')
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    expect(await screen.findByText('Clarify the goal')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('link', { name: /Review and decide/ }))
    await userEvent.click(await screen.findByRole('button', { name: /Approve and generate files/ }))
    expect(await screen.findByRole('heading', { name: 'Execution' })).toBeInTheDocument()
    expect(mock.count('POST', '/api/v1/runs/r1/approve')).toBe(1)
    await waitFor(() => expect(state.stage).toBe('done'))

    await userEvent.click(screen.getAllByRole('link', { name: 'Files' })[0]!)
    expect(await screen.findByText('def add(a, b):', { exact: false })).toBeInTheDocument()

    await userEvent.click(screen.getAllByRole('link', { name: 'History' })[0]!)
    expect(await screen.findByText('A command-line calculator for basic arithmetic')).toBeInTheDocument()

    await userEvent.click(await screen.findByRole('button', { name: /Clear history/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Clear all history?' })
    await userEvent.type(within(dialog).getByLabelText(/Type DELETE/), 'DELETE')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Clear history' }))
    await waitFor(() => expect(mock.count('DELETE', '/api/v1/history')).toBe(1))
    await waitFor(() => expect(screen.queryByText('A command-line calculator for basic arithmetic')).not.toBeInTheDocument())
    expect(screen.getByRole('button', { name: /Clear history/ })).toBeDisabled()
  }, 20_000)

  it('a double-click on Generate plan sends one POST /runs', async () => {
    const { routes } = statefulApi()
    const mock = mockApi(routes)
    slowPosts()
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'A command-line calculator')
    const button = screen.getByRole('button', { name: /Generate plan/ })
    await userEvent.dblClick(button)
    await screen.findByText('Clarify the goal')
    expect(mock.count('POST', '/api/v1/runs')).toBe(1)
  })

  it('a double-click on Approve sends one POST approve', async () => {
    const { routes } = statefulApi()
    const mock = mockApi(routes)
    slowPosts()
    renderApp('/approvals/r1')
    const button = await screen.findByRole('button', { name: /Approve and generate files/ })
    await userEvent.dblClick(button)
    await screen.findByRole('heading', { name: 'Execution' })
    expect(mock.count('POST', '/api/v1/runs/r1/approve')).toBe(1)
  })
})
