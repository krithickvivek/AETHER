import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { apiError, checkpoint, config, entry, health, history, job, mockApi, renderApp, run, type Routes_ } from '../../test/utils'

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history([entry()]) },
  ...over,
})

describe('Planning page', () => {
  it('offers examples and planners from the API and keeps submit disabled until there is a requirement', async () => {
    mockApi(base())
    renderApp('/planning')
    expect(await screen.findByRole('button', { name: 'CLI calculator' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Rule-based/ })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: /Generate plan/ })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'CLI calculator' }))
    expect(screen.getByLabelText('What should be built?')).toHaveValue('A command-line calculator for basic arithmetic')
    expect(screen.getByRole('button', { name: /Generate plan/ })).toBeEnabled()
  })

  it('submits through POST /runs, follows the job, and shows the structured plan', async () => {
    const mock = mockApi(base({
      'POST /api/v1/runs': { status: 202, body: { run_id: 'r1', job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1', run_url: '/api/v1/runs/r1', instance_id: 'abc' } },
      'GET /api/v1/jobs/j1': { body: job() },
      'GET /api/v1/runs/r1': { body: run() },
    }))
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'A command-line calculator')
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    expect(await screen.findByText('Clarify the goal')).toBeInTheDocument()
    expect(screen.getByText('Design the modules')).toBeInTheDocument()
    expect(screen.getByText('Feature: command line')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Review and decide/ })).toHaveAttribute('href', '/approvals/r1')
    expect(mock.lastBody('POST', '/api/v1/runs')).toEqual({ requirement: 'A command-line calculator', planner: 'rule' })
    expect(screen.getByText(/Nothing has been built/)).toBeInTheDocument()
  })

  it('explains why a submission was refused', async () => {
    mockApi(base({ 'POST /api/v1/runs': apiError(429, 'too_many_jobs', 'Too many jobs are running.') }))
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'Something')
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    expect(await screen.findByText('AETHER is busy.')).toBeInTheDocument()
  })

  it('tells the user to start the API with --dev when the page itself is refused', async () => {
    mockApi(base({ 'POST /api/v1/runs': apiError(403, 'origin_not_allowed', 'Requests from this origin are not allowed.') }))
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'Something')
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    expect(await screen.findByText(/python -m aether_api --dev/)).toBeInTheDocument()
  })

  it('refuses over-long requirements and shows the count', async () => {
    mockApi(base({ 'GET /api/v1/config': { body: config({ limits: { requirement_max_chars: 10, history_max_entries: 25 } }) } }))
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'x'.repeat(11))
    expect(screen.getByText('11 / 10')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Generate plan/ })).toBeDisabled()
  })

  it('cannot submit when the API is read-only', async () => {
    mockApi(base({ 'GET /api/v1/config': { body: config({ writes_enabled: false }) } }))
    renderApp('/planning')
    await userEvent.type(await screen.findByLabelText('What should be built?'), 'Something')
    expect(await screen.findByText(/started with --read-only/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Generate plan/ })).toBeDisabled()
  })

  it('warns when the local AI model is not ready but still allows choosing it', async () => {
    mockApi(base({ 'GET /api/v1/planners/ollama/status': { body: { ready: false, message: 'Ollama is not running.', model: 'llama3.2:1b' } } }))
    renderApp('/planning')
    await userEvent.click(await screen.findByRole('button', { name: /Local AI/ }))
    expect(await screen.findByText('The local model is not ready.')).toBeInTheDocument()
    expect(screen.getByText(/Ollama is not running/)).toBeInTheDocument()
  })

  it('shows a failed planning job honestly', async () => {
    mockApi(base({
      'GET /api/v1/jobs/j9': { body: job({ job_id: 'j9', state: 'failed', result: null, error: { code: 'internal_error', message: 'Something went wrong inside the job.' } }) },
      'GET /api/v1/runs/r1': { body: run({ status: 'failed', plan: null, ok: false, error: 'The requirement is empty.' }) },
    }))
    renderApp('/planning/r1?job=j9')
    expect(await screen.findByText('The job failed.')).toBeInTheDocument()
    expect(screen.getByText('Something went wrong inside the job.')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('No plan was produced')).toBeInTheDocument())
  })

  it('reports a job the server no longer knows (for example after a restart)', async () => {
    mockApi(base({ 'GET /api/v1/jobs/old': apiError(404, 'job_not_found', 'There is no job with this id.'), 'GET /api/v1/runs/r1': { body: run(), } , 'GET /api/v1/checkpoint': { body: checkpoint() } }))
    renderApp('/planning/r1?job=old')
    expect(await screen.findByText('This job is no longer known to the server.')).toBeInTheDocument()
  })
})
