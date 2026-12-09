import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { config, entry, health, history, job, mockApi, renderApp, run, type Routes_ } from '../../test/utils'
import { agentState, approvalState } from '../shared/Flow'

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history([entry()]) },
  'GET /api/v1/runs/r1': { body: run() },
  ...over,
})

describe('agent state from real events', () => {
  const events = run().events ?? []

  it('uses the latest event of an agent, and says when an agent was not reached', () => {
    expect(agentState(events, 'Manager')).toMatchObject({ tone: 'done', status: 'Done', detail: 'Understand requirement' })
    expect(agentState(events, 'Developer')).toMatchObject({ tone: 'idle', status: 'Not reached' })
  })

  it('reflects failures and waiting', () => {
    const more = [...events, { time: 't', agent: 'Developer', action: 'Generate project files', status: 'failed', detail: 'x', duration_ms: null }]
    expect(agentState(more, 'Developer').tone).toBe('fail')
    expect(agentState([{ time: 't', agent: 'Manager', action: 'Checkpoint A', status: 'waiting', detail: '', duration_ms: null }], 'Manager').tone).toBe('wait')
  })

  it('takes the Approval node from the API progress strip', () => {
    expect(approvalState(run())).toMatchObject({ tone: 'active', status: 'Waiting for you' })
    expect(approvalState(run({ progress: [{ title: 'Approval', status: 'done', detail: 'Approved' }] }))).toMatchObject({ tone: 'done', status: 'Done' })
    expect(approvalState(run({ progress: [] }))).toMatchObject({ tone: 'idle' })
  })
})

describe('Orchestrator page', () => {
  it('has one project panel, the agent team, the activity area and compact outputs, and no separate coordination or workflow strip', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    expect(await screen.findByRole('region', { name: 'Run overview' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Agent team' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Execution details' })).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Outputs' })).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /Coordination/ })).toBeNull()
    expect(screen.queryByRole('group', { name: /Agent workflow/ })).toBeNull()
    expect(screen.queryByRole('region', { name: 'Agent communication' })).toBeNull()
    // the activity area holds the run's real events under its Events view
    await userEvent.click(screen.getByRole('tab', { name: /Events/ }))
    const log = screen.getByRole('list', { name: 'Agent activity' })
    expect(within(log).getByText('Understand requirement')).toBeInTheDocument()
    expect(within(log).getByText('Build development plan')).toBeInTheDocument()
  })

  it('shows live job progress for a running run and marks it Live', async () => {
    mockApi(base({
      'GET /api/v1/runs/r1': { body: run({ status: 'running', active_job: { job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1' } }) },
      'GET /api/v1/jobs/j1': { body: job({ state: 'running', result: null, finished_at: null, duration_ms: null }) },
    }))
    renderApp('/orchestrator/r1')
    expect(await screen.findByText('Live')).toBeInTheDocument()
    // while the agents work, the dot-matrix loader shows how far along the job is
    expect(await screen.findByRole('status', { name: /Planning: \d+ percent/ })).toBeInTheDocument()
    expect(screen.getByText(/running for/)).toBeInTheDocument()
  })

  it('shows an empty state with a way forward when there are no runs', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([]) } }))
    renderApp('/orchestrator')
    expect(await screen.findByText('Your next engineering project starts here.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Start a New Project' })).toHaveAttribute('href', '/planning')
  })

  it('shows an error when a run cannot be loaded', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { status: 404, body: { error: { code: 'run_not_found', message: 'There is no saved run with this id.', details: null } } } }))
    renderApp('/orchestrator/r1')
    expect(await screen.findByText('Could not load this run.')).toBeInTheDocument()
    expect(screen.getByText('There is no saved run with this id.')).toBeInTheDocument()
  })
})
