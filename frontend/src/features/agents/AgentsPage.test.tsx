import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { AgentInfo, AgentsDirectory } from '../../api/types'
import { config, entry, health, history, mockApi, renderApp, type Routes_ } from '../../test/utils'

const agent = (name: string, over: Partial<AgentInfo> = {}): AgentInfo => ({
  name, domain: 'software', maturity: 'implemented', role: `${name} role.`, responsibilities: [`${name} does its job`], inputs: ['Input A'], outputs: ['Output B'],
  depends_on: [], enabled_by: 'always on', availability: 'available', availability_reason: 'Always on.', ...over,
})
const directory = (over: Partial<AgentsDirectory> = {}): AgentsDirectory => ({
  agents: [
    agent('Manager'), agent('Planner', { depends_on: ['Manager'] }), agent('Reviewer', { availability: 'disabled', availability_reason: 'Verification is off (AETHER_VERIFICATION).', responsibilities: ['Never modify a file'] }),
    agent('Tester', { availability: 'unavailable', availability_reason: 'No sandbox is configured (AETHER_SANDBOX is off).', enabled_by: 'AETHER_VERIFICATION=review+test and AETHER_SANDBOX' }),
    agent('Dataset Intelligence', { domain: 'machine learning', maturity: 'planned', availability: 'planned', responsibilities: [], inputs: [], outputs: [] }),
  ],
  verification: 'off', generation: 'off', sandbox: { engine: 'off', image: null, usable: false, reason: 'No sandbox is configured (AETHER_SANDBOX is off).' },
  latest_review: null, latest_review_run: null, latest_tests: null, latest_tests_run: null, ...over,
})
const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() }, 'GET /api/v1/config': { body: config() }, 'GET /api/v1/history': { body: history([entry()]) },
  'GET /api/v1/agents': { body: directory() }, ...over,
})

describe('Agents workspace', () => {
  it('groups agents by domain and keeps maturity separate from availability', async () => {
    mockApi(base())
    renderApp('/agents')
    const software = await screen.findByRole('region', { name: 'software agents' })
    expect(within(software).getByText('Manager')).toBeInTheDocument()
    expect(within(software).getByText('Switched off')).toBeInTheDocument()   // Reviewer is built but off
    expect(within(software).getByText('Unavailable')).toBeInTheDocument()    // Tester is on but has no sandbox
    const ml = screen.getByRole('region', { name: 'machine learning agents' })
    expect(within(ml).getByText('Roadmap')).toBeInTheDocument()
    expect(within(ml).getByText('0 of 1 built')).toBeInTheDocument()
  })

  it('shows an agent\'s responsibilities, inputs, outputs and dependencies', async () => {
    mockApi(base())
    renderApp('/agents/Planner')
    expect(await screen.findByText('Planner does its job')).toBeInTheDocument()
    expect(screen.getByText('Input A')).toBeInTheDocument()
    expect(screen.getByText('Output B')).toBeInTheDocument()
    expect(screen.getByText('Manager', { selector: 'dd' })).toBeInTheDocument()
  })

  it('shows the Tester\'s sandbox state and does not claim anything ran', async () => {
    mockApi(base())
    renderApp('/agents/Tester')
    expect(await screen.findByText('Sandbox')).toBeInTheDocument()
    expect(screen.getAllByText('No sandbox is configured (AETHER_SANDBOX is off).').length).toBeGreaterThan(0)
    expect(screen.getByText(/never runs generated code on this computer/)).toBeInTheDocument()
    expect(screen.getByText('No test report has been recorded yet.')).toBeInTheDocument()
  })

  it('shows the Reviewer\'s latest real findings with a link to the run', async () => {
    mockApi(base({ 'GET /api/v1/agents': { body: directory({
      latest_review_run: 'r7',
      latest_review: { verdict: 'changes_requested', files_reviewed: 3, blockers: 0, majors: 1, minors: 0, source: 'deterministic static analysis', not_checked: [],
        findings: [{ path: 'db.py', line: 9, severity: 'major', rule: 'sql-injection-risk', message: 'A query is built by joining text.', recommendation: 'Use placeholders.', certainty: '' }], database: null },
    }) } }))
    renderApp('/agents/Reviewer')
    expect(await screen.findByText('A query is built by joining text.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open the run' })).toHaveAttribute('href', '/execution/r7')
  })

  it('says a roadmap agent is not built and offers no capabilities', async () => {
    mockApi(base())
    renderApp('/agents/Dataset%20Intelligence')
    expect(await screen.findByText('On the roadmap. Nothing is built yet.')).toBeInTheDocument()
    expect(screen.queryByText('Responsibilities')).toBeNull()
  })

  it('switches the detail when another agent is chosen', async () => {
    mockApi(base())
    renderApp('/agents')
    await screen.findByText('Manager does its job')
    await userEvent.click(screen.getByRole('button', { name: /Reviewer/ }))
    expect(await screen.findByText('Never modify a file')).toBeInTheDocument()
    expect(screen.getByText('Verification is off (AETHER_VERIFICATION).', { selector: 'p' })).toBeInTheDocument()
  })

  it('is reachable from the navigation', async () => {
    mockApi(base())
    renderApp('/')
    expect(await screen.findByRole('link', { name: 'Agents' })).toHaveAttribute('href', '/agents')
  })
})
