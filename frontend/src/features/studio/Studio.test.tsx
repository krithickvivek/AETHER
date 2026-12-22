import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { AgentMessage, AgentRunState, Run } from '../../api/types'
import { apiError, health, mockApi, renderApp, run, type Routes_ } from '../../test/utils'
import { buildStudio } from './studioModel'

const state = (name: string, st: AgentRunState['state'], over: Partial<AgentRunState> = {}): AgentRunState =>
  ({ name, state: st, detail: '', in_run: true, last_action: '', depends_on: [], task: '', ...over })
const message = (id: number, sender: string, recipient: string, kind: AgentMessage['kind'], summary: string, over: Partial<AgentMessage> = {}): AgentMessage =>
  ({ id, sender, recipient, kind, task_id: '', time: `2026-12-01T10:00:0${id}`, summary, payload: {}, status: '', event: null, parent: null, refs: {}, direct: false, ...over })

const failedRun = (over: Partial<Run> = {}): Run => run({
  status: 'failed', developer_error: 'The Developer could not write app.py', project_id: null,
  agent_states: [
    state('Manager', 'completed'), state('Planner', 'completed', { detail: '6 steps' }), state('Developer', 'failed', { detail: 'could not write app.py', depends_on: ['Planner'] }),
    state('Reviewer', 'skipped', { depends_on: ['Developer'], detail: 'Skipped: the Developer failed' }), state('Tester', 'queued', { depends_on: ['Developer'] }), state('Architect', 'idle', { in_run: false }),
  ],
  handoffs: [
    { source: 'Planner', target: 'Developer', status: 'handed_off', task_id: 't2', message_id: 3 }, { source: 'Developer', target: 'Reviewer', status: 'blocked', task_id: '', message_id: null },
    { source: 'Developer', target: 'Tester', status: 'waiting', task_id: '', message_id: null },
  ],
  messages: [message(1, 'Manager', 'Planner', 'delegation', 'Build development plan', { task_id: 't1' }), message(3, 'Manager', 'Developer', 'delegation', 'Generate project files', { task_id: 't2' })],
  events: [
    { time: '2026-12-01T10:00:05', agent: 'Developer', action: 'Generate files (attempt 1 of 2)', status: 'failed', detail: 'disk full', duration_ms: null },
    { time: '2026-12-01T10:00:06', agent: 'Developer', action: 'Generate files (attempt 2 of 2)', status: 'failed', detail: 'disk full', duration_ms: null },
  ],
  ...over,
})

describe('buildStudio', () => {
  it('draws only the agents of the run, with the recorded dependencies and states', () => {
    const studio = buildStudio(failedRun())
    expect(studio.nodes.map((n) => n.id).sort()).toEqual(['Developer', 'Manager', 'Planner', 'Reviewer', 'Tester'])   // the Architect is not in this run
    const byId = Object.fromEntries(studio.nodes.map((n) => [n.id, n]))
    expect(byId.Developer!.state).toBe('failed')
    expect(byId.Reviewer!.state).toBe('blocked')    // skipped because its dependency failed
    expect(byId.Tester!.state).toBe('queued')
    expect(byId.Developer!.layer).toBeGreaterThan(byId.Planner!.layer)
    expect(byId.Tester!.layer).toBeGreaterThan(byId.Developer!.layer)
    expect(studio.edges.filter((e) => e.kind === 'handoff').map((e) => `${e.source}>${e.target}:${e.status}`).sort())
      .toEqual(['Developer>Reviewer:blocked', 'Developer>Tester:waiting', 'Planner>Developer:handed_off'])
    expect(studio.edges.filter((e) => e.kind === 'delegation').map((e) => e.target).sort()).toEqual(['Developer', 'Planner'])   // only the Manager's recorded delegations
  })

  it('reads retries from the recorded attempt text and invents none', () => {
    const studio = buildStudio(failedRun())
    expect(studio.nodes.find((n) => n.id === 'Developer')!.attempts).toEqual({ current: 2, total: 2 })
    expect(studio.nodes.find((n) => n.id === 'Planner')!.attempts).toBeNull()
  })

  it('shows an approval node only when an approval is recorded or awaited, and counts only real states', () => {
    const waiting = buildStudio(run({ status: 'awaiting_approval', approvals: [], agent_states: [state('Manager', 'completed'), state('Planner', 'completed')] }))
    expect(waiting.awaitingApproval).toBe(true)
    expect(waiting.nodes.find((n) => n.id === 'approval:A')!.state).toBe('awaiting_approval')
    expect(waiting.counts.completed).toBe(2)
    const none = buildStudio(run({ status: 'completed', approvals: [], agent_states: [state('Manager', 'completed')] }))
    expect(none.nodes.some((n) => n.kind === 'approval')).toBe(false)
    const approved = buildStudio(run({ status: 'completed', approvals: [{ checkpoint: 'A', decision: 'approved', time: '2026-12-01T10:00:00', note: '', choice: '' }], agent_states: [state('Manager', 'completed')] }))
    expect(approved.nodes.find((n) => n.id === 'approval:A')!.state).toBe('approved')
  })

  it('has no nodes for a run with no plan', () => {
    expect(buildStudio(run({ status: 'running', approvals: [], agent_states: [] })).nodes).toEqual([])
  })
})

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() }, 'GET /api/v1/runs/r1': { body: failedRun() },
  'GET /api/v1/runs/r1/trace': { body: { run_id: 'r1', status: 'failed', decisions: [], steps: [
    { task_id: 't2', agent: 'Developer', kind: 'delegation', title: 'Generate project files', reason: 'the plan was approved', status: 'failed', requested: 3, requested_at: '2026-12-01T10:00:03', caused_by: null, inputs: {}, answered: null, answered_at: '', event: null, raised: [], direct: [] }] } },
  ...over,
})

describe('StudioPage', () => {
  it('shows the graph with states that agree with the run and a failure that is visible', async () => {
    mockApi(base())
    renderApp('/studio/r1')
    const graph = await screen.findByRole('group', { name: 'Execution graph' })
    const developer = within(graph).getByRole('button', { name: /^Developer: Failed, attempt 2 of 2/ })
    expect(developer).toHaveAttribute('data-state', 'failed')
    expect(within(graph).getByRole('button', { name: /^Reviewer: Blocked/ })).toHaveAttribute('data-state', 'blocked')
    expect(within(graph).getByRole('button', { name: /^Tester: Queued/ })).toBeInTheDocument()
    expect(within(graph).queryByRole('button', { name: /^Architect/ })).toBeNull()
    expect(screen.getByText('The Developer failed')).toBeInTheDocument()
    expect(screen.getByText(/2 of 5 agents completed|2 of 5 agents completed, 2 failed or blocked/)).toBeInTheDocument()
    expect(screen.queryByText(/%/)).toBeNull()   // no invented percentages
  })

  it('selecting a node shows its recorded tasks, retries and events', async () => {
    mockApi(base())
    renderApp('/studio/r1')
    await userEvent.click(await screen.findByRole('button', { name: /^Developer:/ }))
    const details = screen.getByLabelText('Details')
    expect(within(details).getByText('Retried: attempt 2 of 2')).toBeInTheDocument()
    expect(within(within(details).getByLabelText('Assigned tasks')).getByText('Generate project files')).toBeInTheDocument()
    expect(within(details).getByText(/the plan was approved/)).toBeInTheDocument()
    expect(within(details).getAllByText(/Generate files \(attempt/)).toHaveLength(2)
  })

  it('is operable from the keyboard', async () => {
    mockApi(base())
    renderApp('/studio/r1')
    const node = await screen.findByRole('button', { name: /^Planner:/ })
    node.focus()
    await userEvent.keyboard('{Enter}')
    expect(node).toHaveAttribute('aria-pressed', 'true')
  })

  it('shows a load error and an empty state honestly', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': apiError(404, 'run_not_found', 'There is no saved run with this id.') }))
    renderApp('/studio/r1')
    expect(await screen.findByText('This execution could not be loaded.')).toBeInTheDocument()
  })

  it('says so when no plan has been recorded yet', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: run({ status: 'running', agent_states: [] }) } }))
    renderApp('/studio/r1')
    expect(await screen.findByText('No agents have been planned yet')).toBeInTheDocument()
  })
})
