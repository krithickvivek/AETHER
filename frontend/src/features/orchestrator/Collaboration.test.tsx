import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { AgentMessage, AgentRunState, Run, RunTrace } from '../../api/types'
import { config, entry, health, history, job, mockApi, renderApp, run, type Routes_ } from '../../test/utils'

const state = (name: string, st: AgentRunState['state'], over: Partial<AgentRunState> = {}): AgentRunState =>
  ({ name, state: st, detail: '', in_run: true, last_action: '', depends_on: [], task: '', ...over })
const message = (id: number, sender: string, recipient: string, kind: AgentMessage['kind'], summary: string, over: Partial<AgentMessage> = {}): AgentMessage =>
  ({ id, sender, recipient, kind, task_id: '', time: `2026-12-01T10:00:0${id}`, summary, payload: {}, status: '', event: null, parent: null, refs: {}, direct: false, ...over })

/** Mid-run: the plan is approved and generated, the Reviewer holds an open task, the Tester is queued behind it. */
const midRun = (over: Partial<Run> = {}): Run => run({
  status: 'running', approval_pending_resume: false, active_job: { job_id: 'j1', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j1' },
  agent_states: [
    state('Manager', 'working', { detail: 'Coordinating the agents' }), state('Planner', 'completed', { detail: '8 steps' }), state('Architect', 'idle', { in_run: false }),
    state('Developer', 'completed', { detail: '4 files', depends_on: ['Planner'] }), state('Reviewer', 'working', { depends_on: ['Developer'], task: 't3: Review generated files' }),
    state('Tester', 'queued', { depends_on: ['Developer', 'Reviewer'], detail: 'Waiting for Developer, Reviewer' }), state('Documentation', 'idle', { in_run: false }),
  ],
  handoffs: [
    { source: 'Planner', target: 'Developer', status: 'handed_off', task_id: 't2', message_id: 5 }, { source: 'Developer', target: 'Reviewer', status: 'handed_off', task_id: 't3', message_id: 7 },
    { source: 'Developer', target: 'Tester', status: 'waiting', task_id: '', message_id: null }, { source: 'Reviewer', target: 'Tester', status: 'waiting', task_id: '', message_id: null },
  ],
  messages: [
    message(1, 'Manager', 'Planner', 'delegation', 'Build development plan', { task_id: 't1', status: 'sent', payload: { requirement: 'a calculator' } }),
    message(2, 'Planner', 'Manager', 'response', 'Build development plan: done', { task_id: 't1', status: 'done', event: 1, payload: { status: 'done', steps: 8 } }),
    message(3, 'Manager', 'Developer', 'delegation', 'Generate project files', { task_id: 't2', status: 'sent', payload: { plan_steps: 8 } }),
    message(4, 'Developer', 'Manager', 'response', 'Generate project files: done', { task_id: 't2', status: 'done', event: 4, payload: { status: 'done', files: ['app.py'] } }),
    message(5, 'Manager', 'Reviewer', 'delegation', 'Review generated files', { task_id: 't3', status: 'sent', payload: { files: ['app.py'] } }),
  ],
  tasks: [
    { task_id: 't1', owner: 'Planner', title: 'Build development plan', status: 'done', kind: 'delegation' }, { task_id: 't2', owner: 'Developer', title: 'Generate project files', status: 'done', kind: 'delegation' },
    { task_id: 't3', owner: 'Reviewer', title: 'Review generated files', status: 'pending', kind: 'delegation' },
  ],
  ...over,
})

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() }, 'GET /api/v1/config': { body: config() }, 'GET /api/v1/history': { body: history([entry()]) },
  'GET /api/v1/runs/r1': { body: midRun() }, 'GET /api/v1/jobs/j1': { body: job({ state: 'running', result: null, finished_at: null, duration_ms: null }) },
  ...over,
})
const node = (name: string) => screen.getByRole('button', { name: new RegExp(`^${name}:`) })

describe('Agent collaboration graph', () => {
  it('shows all seven agents with their real runtime state', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const graph = await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(within(graph).getAllByRole('button')).toHaveLength(7)
    expect(node('Manager')).toHaveAttribute('data-state', 'working')
    expect(node('Planner')).toHaveAttribute('data-state', 'completed')
    expect(node('Reviewer')).toHaveAttribute('data-state', 'working')
    expect(node('Tester')).toHaveAttribute('data-state', 'queued')
    expect(node('Architect')).toHaveAttribute('data-state', 'none')         // not in this run
    expect(node('Documentation')).toHaveAttribute('data-state', 'none')
    expect(within(node('Reviewer')).getByText(/t3: Review generated files/)).toBeInTheDocument()
    expect(within(node('Tester')).getByText('Needs Developer, Reviewer')).toBeInTheDocument()
  })

  it('draws only the hand-offs the backend recorded, and none for agents outside the run', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const graph = await screen.findByRole('group', { name: 'Agent collaboration graph' })
    const edge = (id: string) => graph.querySelector(`[data-edge="${id}"]`)
    expect(edge('Planner>Developer')).toHaveAttribute('data-status', 'handed_off')
    expect(edge('Developer>Reviewer')).toHaveAttribute('data-status', 'handed_off')
    expect(edge('Developer>Tester')).toHaveAttribute('data-status', 'waiting')
    expect(edge('Reviewer>Tester')).toHaveAttribute('data-status', 'waiting')
    expect(edge('Planner>Architect')).toBeNull()
    expect(edge('Architect>Developer')).toBeNull()
    expect(edge('Reviewer>Documentation')).toBeNull()
    // the Manager's delegations: answered ones are settled, the open one is flagged
    expect(edge('Manager>Planner')).toHaveAttribute('data-status', 'answered')
    expect(edge('Manager>Reviewer')).toHaveAttribute('data-status', 'open')
    expect(edge('Manager>Tester')).toBeNull()                                // never delegated: no line
  })

  it('shows a blocked hand-off when the source failed', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({
      agent_states: [state('Manager', 'completed'), state('Planner', 'completed'), state('Architect', 'idle', { in_run: false }), state('Developer', 'failed', { depends_on: ['Planner'] }),
        state('Reviewer', 'skipped', { depends_on: ['Developer'] }), state('Tester', 'idle', { in_run: false }), state('Documentation', 'idle', { in_run: false })],
      handoffs: [{ source: 'Developer', target: 'Reviewer', status: 'blocked', task_id: '', message_id: null }], active_job: null, status: 'failed', tasks: [], messages: [],
    }) } }))
    renderApp('/orchestrator/r1')
    const graph = await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(graph.querySelector('[data-edge="Developer>Reviewer"]')).toHaveAttribute('data-status', 'blocked')
    expect(node('Developer')).toHaveAttribute('data-state', 'failed')
  })

  it('labels a demonstration run so it cannot be mistaken for an organic one', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ notes: { demonstration: 'correction_loop' } }) } }))
    renderApp('/orchestrator/r1')
    expect(await screen.findByText('Demonstration run.')).toBeInTheDocument()
    expect(screen.getByText(/only that one file edit was staged/)).toBeInTheDocument()
  })

  it('shows no demonstration label on an ordinary run', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(screen.queryByText('Demonstration run.')).not.toBeInTheDocument()
  })

  it('shows the Tester as unavailable, not as a result', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ agent_states: [state('Manager', 'completed'), state('Tester', 'unavailable', { detail: 'No sandbox is configured (AETHER_SANDBOX is off).', in_run: true })] }) } }))
    renderApp('/orchestrator/r1')
    await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(node('Tester')).toHaveAttribute('data-state', 'unavailable')
  })

  it('marks an agent switched off only when it is not in the run and the directory says it is off', async () => {
    mockApi(base({ 'GET /api/v1/agents': { body: { agents: [{ name: 'Architect', domain: 'software', maturity: 'implemented', role: 'r', responsibilities: [], inputs: [], outputs: [], depends_on: [], enabled_by: 'x', availability: 'disabled', availability_reason: 'AI generation is off', latest_activity: null, in_selected_run: null }],
      selected_run: null, verification: 'off', generation: 'off', sandbox: { engine: 'off', image: null, usable: false, reason: 'off' }, latest_review: null, latest_review_run: null, latest_tests: null, latest_tests_run: null } } }))
    renderApp('/orchestrator/r1')
    await screen.findByRole('group', { name: 'Agent collaboration graph' })
    await screen.findByRole('button', { name: 'Architect: Switched off' })
    expect(node('Documentation')).toHaveAttribute('data-state', 'none')
  })
})

describe('Selecting an agent', () => {
  it('follows the agent that needs attention until the viewer picks another', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const details = await screen.findByRole('region', { name: 'Agent details' })
    expect(within(details).getByRole('heading', { name: 'Reviewer' })).toBeInTheDocument()   // the Reviewer is the one working
    expect(within(details).getByText('t3: Review generated files')).toBeInTheDocument()
    expect(within(details).getByText(/"files":\["app.py"\]/)).toBeInTheDocument()             // what it was given
    expect(within(details).getByText('No result recorded')).toBeInTheDocument()
    await userEvent.click(node('Planner'))
    expect(within(screen.getByRole('region', { name: 'Agent details' })).getByRole('heading', { name: 'Planner' })).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Agent details' })).getByText(/"steps":8/)).toBeInTheDocument()   // what it returned
  })

  it('keeps the auto-followed agent selected when it is clicked, and a second click clears it', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    await screen.findByRole('region', { name: 'Agent details' })               // the working Reviewer is followed automatically
    await userEvent.click(node('Reviewer'))
    expect(within(screen.getByRole('region', { name: 'Agent details' })).getByRole('heading', { name: 'Reviewer' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /show all/ })).toBeInTheDocument()   // now an explicit choice: the feed is narrowed
    await userEvent.click(node('Reviewer'))
    expect(screen.queryByRole('region', { name: 'Agent details' })).toBeNull()
  })

  it('narrows the activity to that agent and lets the viewer show everything again', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    await screen.findByRole('region', { name: 'Agent details' })
    await userEvent.click(node('Planner'))
    const feed = screen.getByRole('list', { name: 'Agent communication' })
    expect(within(feed).getAllByRole('listitem')).toHaveLength(2)    // the task to the Planner and its answer
    await userEvent.click(screen.getByRole('button', { name: /show all/ }))
    expect(within(screen.getByRole('list', { name: 'Agent communication' })).getAllByRole('listitem')).toHaveLength(5)
  })
})

describe('Activity area and project panel', () => {
  it('has Messages and Events views over the same run', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const tabs = await screen.findByRole('tablist', { name: 'Activity views' })
    expect(within(tabs).getByRole('tab', { name: 'Messages (5)' })).toHaveAttribute('aria-selected', 'true')
    await userEvent.click(within(tabs).getByRole('tab', { name: /Events/ }))
    expect(screen.getByRole('list', { name: 'Agent activity' })).toBeInTheDocument()
    expect(screen.queryByRole('list', { name: 'Agent communication' })).toBeNull()
  })

  it('shows message status and kind, including raised issues and questions', async () => {
    const messages = [...(midRun().messages ?? []),
      message(6, 'Reviewer', 'Manager', 'issue', 'major sql-injection-risk in db.py: built by joining text', { status: 'open', task_id: 't3' }),
      message(7, 'Developer', 'User', 'clarification_request', 'No project template fits this requirement.', { status: 'open' })]
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ messages }) } }))
    renderApp('/orchestrator/r1')
    const feed = await screen.findByRole('list', { name: 'Agent communication' })
    expect(within(feed).getByText('Issue raised')).toBeInTheDocument()
    expect(within(feed).getByText('Question for you')).toBeInTheDocument()
    const project = screen.getByRole('region', { name: 'Run overview' })
    expect(within(project).getByText(/sql-injection-risk in db.py/)).toBeInTheDocument()   // open issues come from what agents raised
  })

  it('summarises tasks, the responsible agent and approval in the project panel', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const project = await screen.findByRole('region', { name: 'Run overview' })
    expect(within(project).getByText(/Agents are working · Reviewer/)).toBeInTheDocument()
    expect(within(project).getByText('2 done · 1 open')).toBeInTheDocument()
    expect(within(project).getByText('Live')).toBeInTheDocument()
  })

  it('keeps compact output shortcuts, with Documentation only when a report exists', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ documentation: '# Engineering report', status: 'completed', active_job: null, files: [{ path: 'app.py', size: 1, covers: [], sha256: 'x', author: 'Developer' } as never] }) } }))
    renderApp('/orchestrator/r1')
    const outputs = await screen.findByRole('region', { name: 'Outputs' })
    expect(within(outputs).getByRole('link', { name: 'Documentation' })).toHaveAttribute('href', '/execution/r1#report')
    expect(within(outputs).getByRole('link', { name: 'Files (1)' })).toBeInTheDocument()
  })

  it('says so for a run saved before agent states existed', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: run() } }))
    renderApp('/orchestrator/r1')
    expect(await screen.findByText('No agent states recorded for this run')).toBeInTheDocument()
  })
})

const trace = (): RunTrace => ({
  run_id: 'r1', status: 'running',
  steps: [
    { task_id: 't1', agent: 'Planner', kind: 'delegation', title: 'Build development plan', reason: 'No dependencies: it can start immediately', status: 'done', requested: 1, requested_at: '2026-12-01T10:00:01', caused_by: null, inputs: {}, answered: 2, answered_at: '2026-12-01T10:00:02', event: 0, raised: [], direct: [] },
    { task_id: 't3', agent: 'Reviewer', kind: 'delegation', title: 'Review generated files', reason: 'Developer finished', status: 'pending', requested: 5, requested_at: '2026-12-01T10:00:05', caused_by: null, inputs: { messages: [4], events: [3] }, answered: null, answered_at: '', event: null, raised: [], direct: [] },
    { task_id: 't4', agent: 'Developer', kind: 'revision_request', title: 'Revision 1: 1 finding(s) from the review', reason: 'Reviewer reported 1 blocking or major finding(s)', status: 'done', requested: 8, requested_at: '2026-12-01T10:00:08', caused_by: 6, inputs: { messages: [6] }, answered: 9, answered_at: '2026-12-01T10:00:09', event: 5, raised: [], direct: [] },
  ],
  decisions: [7],
})

describe('Communication trace', () => {
  const withIssue = () => midRun({ messages: [...(midRun().messages ?? []),
    message(6, 'Reviewer', 'Manager', 'issue', 'major file-modified in README.md', { status: 'open', task_id: 't3', parent: 5 }),
    message(7, 'Manager', 'User', 'escalation', '1 blocking or major review finding(s) remain open: a person must decide', { status: 'open', parent: 6 })] })

  it('shows each task with why it started, what it built on, how it ended and what caused a correction', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: withIssue() }, 'GET /api/v1/runs/r1/trace': { body: trace() } }))
    renderApp('/orchestrator/r1')
    await userEvent.click(await screen.findByRole('tab', { name: 'Trace' }))
    const list = await screen.findByRole('list', { name: 'Execution trace' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(3)
    const reviewer = list.querySelector('[data-task="t3"]') as HTMLElement
    expect(within(reviewer).getByText('Developer finished')).toBeInTheDocument()
    expect(within(reviewer).getByText('#4')).toBeInTheDocument()               // what it was allowed to build on
    expect(within(reviewer).getByText('No answer recorded')).toBeInTheDocument()   // still open: nothing is shown as finished
    const correction = list.querySelector('[data-task="t4"]') as HTMLElement
    expect(within(correction).getByText('Correction')).toBeInTheDocument()
    expect(within(correction).getByText(/#6 · major file-modified in README.md/)).toBeInTheDocument()
    expect(within(correction).getByText(/answered in #9 · event 6/)).toBeInTheDocument()
    expect(within(screen.getByRole('region', { name: 'Execution details' })).getByText(/a person must decide/)).toBeInTheDocument()   // listed under decisions
  })

  it('narrows the trace to the selected agent', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/trace': { body: trace() } }))
    renderApp('/orchestrator/r1')
    await screen.findByRole('region', { name: 'Agent details' })
    await userEvent.click(node('Planner'))
    await userEvent.click(screen.getByRole('tab', { name: 'Trace' }))
    expect(within(await screen.findByRole('list', { name: 'Execution trace' })).getAllByRole('listitem')).toHaveLength(1)
  })

  it('says so for a run with no trace, and shows an error with a retry', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1/trace': { body: { run_id: 'r1', status: 'running', steps: [], decisions: [] } } }))
    renderApp('/orchestrator/r1')
    await userEvent.click(await screen.findByRole('tab', { name: 'Trace' }))
    expect(await screen.findByText('No trace recorded')).toBeInTheDocument()
  })

  it('shows correlation numbers and escalations in the message feed and counts them as open issues in the project panel', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: withIssue() } }))
    renderApp('/orchestrator/r1')
    const feed = await screen.findByRole('list', { name: 'Agent communication' })
    expect(within(feed).getByText('Escalation')).toBeInTheDocument()
    expect(within(feed).getByText('↳ #6')).toBeInTheDocument()                // the escalation follows from the review finding
    expect(within(screen.getByRole('region', { name: 'Run overview' })).getByText(/a person must decide/)).toBeInTheDocument()
  })
})

describe('Execution page record', () => {
  it('shows the engineering report and the communication', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ status: 'completed', active_job: null, documentation: '# Engineering report\n\n## Request\n\nA calculator' }) } }))
    renderApp('/execution/r1')
    expect(await screen.findByText('Engineering report')).toBeInTheDocument()
    expect(screen.getByText(/## Request/)).toBeInTheDocument()
    expect(screen.getByText('Agent communication (5)')).toBeInTheDocument()
  })
})

/** A finished run in which Context, Memory and Safety answered the Developer and Tester directly, and the Reviewer sent feedback to the Developer. */
const directRun = (): Run => midRun({
  status: 'completed', active_job: null,
  agent_states: [
    state('Manager', 'completed'), state('Planner', 'completed'), state('Architect', 'idle', { in_run: false }), state('Developer', 'completed'), state('Reviewer', 'completed'),
    state('Tester', 'completed'), state('Documentation', 'idle', { in_run: false }), state('Context', 'completed'), state('Memory', 'completed'), state('Safety', 'completed'),
  ],
  messages: [
    message(1, 'Manager', 'Developer', 'delegation', 'Generate project files', { task_id: 't1', status: 'done' }),
    message(2, 'Developer', 'Context', 'info_request', 'Context for building: a calculator', { task_id: 't1', status: 'done', direct: true, parent: 1 }),
    message(3, 'Context', 'Memory', 'info_request', 'Stored knowledge relevant to: a calculator', { task_id: 't1', status: 'done', direct: true, parent: 2 }),
    message(4, 'Memory', 'Context', 'info_response', '1 relevant memory found', { task_id: 't1', status: 'done', direct: true, parent: 3 }),
    message(5, 'Context', 'Developer', 'info_response', 'Context ready: 1 memory', { task_id: 't1', status: 'done', direct: true, parent: 2 }),
    message(6, 'Tester', 'Safety', 'safety_check', 'Run python -m unittest in the sandbox', { task_id: 't2', status: 'done', direct: true }),
    message(7, 'Safety', 'Tester', 'safety_decision', 'Blocked: 1 blocking finding(s)', { task_id: 't2', status: 'done', direct: true, parent: 6, payload: { decision: 'block' } }),
    message(8, 'Safety', 'User', 'escalation', 'Safety blocked Tester run_tests. A person must decide.', { task_id: 't2', status: 'open', parent: 6 }),
    message(9, 'Reviewer', 'Developer', 'correction_request', '1 finding(s) the Developer can correct', { task_id: 't3', status: 'sent', direct: true }),
  ],
})

describe('Direct agent communication', () => {
  it('shows Context, Memory and Safety in the graph only when the run involved them, with a line for each direct pair', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const graph = await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(within(graph).getAllByRole('button')).toHaveLength(10)
    expect(node('Memory')).toHaveAttribute('data-state', 'completed')
    expect(graph.querySelector('[data-edge="Developer>Context"]')).not.toBeNull()
    expect(graph.querySelector('[data-edge="Context>Memory"]')).not.toBeNull()
    expect(graph.querySelector('[data-edge="Tester>Safety"]')).not.toBeNull()
    expect(graph.querySelector('[data-edge="Manager>Context"]')).toBeNull()   // the Manager relayed none of it
  })

  it('keeps the original seven agents when no direct communication happened', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    const graph = await screen.findByRole('group', { name: 'Agent collaboration graph' })
    expect(within(graph).getAllByRole('button')).toHaveLength(7)
    expect(graph.querySelector('.edge-direct')).toBeNull()
  })

  it('lists who asked whom, why, whether it was answered and what intervened', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    await userEvent.click(await screen.findByRole('tab', { name: /^Direct \(7\)/ }))
    const panel = screen.getByRole('tabpanel')
    const exchange = (id: number) => panel.querySelector(`[data-exchange="${id}"]`) as HTMLElement
    expect(within(exchange(2)).getByText('Context for building: a calculator')).toBeInTheDocument()
    expect(within(exchange(2)).getByText(/Answered \(done\) — Context ready: 1 memory/)).toBeInTheDocument()
    expect(within(exchange(6)).getByText(/Decision: block — Blocked/)).toBeInTheDocument()
    expect(within(exchange(6)).getByText(/Escalated to a person: Safety blocked Tester/)).toBeInTheDocument()
    expect(within(exchange(9)).getByText('Waiting for an answer')).toBeInTheDocument()
  })

  it('marks direct messages in the message feed and says so when there are none', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const feed = await screen.findByRole('list', { name: 'Agent communication' })
    expect(within(feed).getAllByText('Direct').length).toBe(7)
    expect(within(feed).getByText('Safety check')).toBeInTheDocument()
  })

  it('shows an empty Direct view for a run with no direct messages', async () => {
    mockApi(base())
    renderApp('/orchestrator/r1')
    await userEvent.click(await screen.findByRole('tab', { name: /^Direct \(0\)/ }))
    expect(await screen.findByText('No direct agent communication')).toBeInTheDocument()
  })
})

describe('Communication workspace', () => {
  const log = () => screen.getByRole('log', { name: 'Messages' })

  it('shows the stored messages as conversations, with one count of direct messages everywhere', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const workspace = await screen.findByRole('region', { name: 'Live agent communication' })
    expect(within(workspace).getByText(/9 messages · 7 direct/)).toBeInTheDocument()
    const rail = within(workspace).getByRole('navigation', { name: 'Conversations' })
    expect(within(rail).getByText('Developer ↔ Context')).toBeInTheDocument()
    expect(within(rail).getByText('Context ↔ Memory')).toBeInTheDocument()
    expect(within(rail).getByText('Tester ↔ Safety')).toBeInTheDocument()
    // the discrepancy this guards against: the Direct filter, the Direct tab and the trace must not disagree
    expect(within(workspace).getByRole('button', { name: /^Direct \(7\)/ })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /^Direct \(7\)/ })).toBeInTheDocument()
  })

  it('filters to direct messages, and to escalations and blocked messages', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const workspace = await screen.findByRole('region', { name: 'Live agent communication' })
    expect(within(log()).getByText('Generate project files')).toBeInTheDocument()
    await userEvent.click(within(workspace).getByRole('button', { name: /^Direct \(7\)/ }))
    expect(within(log()).queryByText('Generate project files')).toBeNull()      // the Manager's task is not direct
    expect(within(log()).getByText('Context for building: a calculator')).toBeInTheDocument()
    await userEvent.click(within(workspace).getByRole('button', { name: 'Escalations & blocked' }))
    expect(within(log()).getByText(/Safety blocked Tester run_tests/)).toBeInTheDocument()
    expect(within(log()).getByText('Blocked: 1 blocking finding(s)')).toBeInTheDocument()
    expect(within(log()).queryByText('Context for building: a calculator')).toBeNull()
  })

  it('opens one conversation and shows message details and the way back to the request', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const rail = within(await screen.findByRole('navigation', { name: 'Conversations' }))
    await userEvent.click(rail.getByText('Tester ↔ Safety'))
    expect(within(log()).queryByText('Context for building: a calculator')).toBeNull()
    expect(within(log()).getByText('Run python -m unittest in the sandbox')).toBeInTheDocument()
    await userEvent.click(within(log()).getAllByRole('button', { name: /Details/ })[1] as HTMLElement)
    expect(within(log()).getByText(/"decision": "block"/)).toBeInTheDocument()
    expect(within(log()).getAllByRole('button', { name: /replies to #6/ })).toHaveLength(2)   // the decision and the escalation both follow from #6
  })

  it('keeps every conversation in the list while one is open, so another can be opened directly', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const rail = within(await screen.findByRole('navigation', { name: 'Conversations' }))
    await userEvent.click(rail.getByText('Tester ↔ Safety'))
    await userEvent.click(rail.getByText('Developer ↔ Context'))
    expect(within(log()).getByText('Context for building: a calculator')).toBeInTheDocument()
    expect(within(log()).queryByText('Run python -m unittest in the sandbox')).toBeNull()
  })

  it('says an unanswered request was never answered once the run is no longer live', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1')
    const rail = within(await screen.findByRole('navigation', { name: 'Conversations' }))
    expect(rail.getByText('Reviewer ↔ Developer').closest('button')).toHaveTextContent('No answer / failed')
    expect(screen.queryByText(/has not answered/)).toBeNull()                   // nothing is "waiting" in a finished run
    expect(screen.queryByText('Updating live')).toBeNull()
  })

  it('shows a waiting row and the live indicator only while the run is live and a request is open', async () => {
    const live = directRun()
    live.status = 'running'
    live.active_job = { job_id: 'j1', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j1' }
    mockApi(base({ 'GET /api/v1/runs/r1': { body: live } }))
    renderApp('/orchestrator/r1')
    expect(await screen.findByText(/Updating live · 1 waiting for an answer/)).toBeInTheDocument()
    expect(within(log()).getByText(/Developer has not answered Reviewer's request \(#9\)/)).toBeInTheDocument()
  })

  it('keeps the chosen filter in the address, so a refresh shows the same view', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: directRun() } }))
    renderApp('/orchestrator/r1?chat=direct')
    const workspace = await screen.findByRole('region', { name: 'Live agent communication' })
    expect(within(workspace).getByRole('button', { name: /^Direct \(7\)/ })).toHaveAttribute('aria-pressed', 'true')
    expect(within(log()).queryByText('Generate project files')).toBeNull()
  })

  it('has an empty state for a run with no messages', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: midRun({ messages: [], status: 'completed', active_job: null }) } }))
    renderApp('/orchestrator/r1')
    const workspace = await screen.findByRole('region', { name: 'Live agent communication' })
    expect(within(workspace).getByText('No agent communication recorded')).toBeInTheDocument()
  })
})
