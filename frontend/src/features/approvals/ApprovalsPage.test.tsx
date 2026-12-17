import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { apiError, checkpoint, config, entry, health, history, job, mockApi, renderApp, run, type Routes_ } from '../../test/utils'

const accepted = (state: 'running' | 'succeeded' = 'running') => ({
  status: 202,
  body: { run: run({ approval_pending_resume: true }), job: { job_id: 'j2', kind: 'approve', state, status_url: '/api/v1/jobs/j2' }, instance_id: 'abc' },
})

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/history': { body: history([entry()]) },
  'GET /api/v1/runs/r1': { body: run() },
  'GET /api/v1/runs/r1/checkpoint': { body: checkpoint() },
  'GET /api/v1/jobs/j2': { body: job({ job_id: 'j2', kind: 'approve', state: 'succeeded', result: { run_status: 'completed', ok: true, ai_generated: false, fallback_reason: null, files_count: 4, warnings: [] } }) },
  ...over,
})

const verificationBody = (value: 'off' | 'review') => ({
  value, source: value === 'off' ? 'default' : 'saved', pinned: false, environment_value: null, saved_value: value === 'off' ? null : value, problem: null, writable: true,
  choices: [], sandbox: { engine: 'off', image: null, usable: false, reason: 'No sandbox.' },
})

describe('Correction-loop demonstration', () => {
  it('is offered only when verification is on, and is sent as a named, labelled option', async () => {
    const mock = mockApi(base({ 'GET /api/v1/settings/verification': { body: verificationBody('review') }, 'POST /api/v1/runs/r1/approve': accepted() }))
    renderApp('/approvals/r1')
    const box = await screen.findByRole('checkbox', { name: /Demonstrate the correction loop/ })
    await waitFor(() => expect(box).toBeEnabled())
    expect(screen.getByText(/The run is marked as a demonstration/)).toBeInTheDocument()
    await userEvent.click(box)
    await userEvent.click(screen.getByRole('button', { name: /Approve and generate files/ }))
    await waitFor(() => expect(mock.count('POST', '/api/v1/runs/r1/approve')).toBe(1))
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: '', demonstration: 'correction_loop' })
  })

  it('is disabled with the reason while verification is off, and never sent', async () => {
    const mock = mockApi(base({ 'GET /api/v1/settings/verification': { body: verificationBody('off') }, 'POST /api/v1/runs/r1/approve': accepted() }))
    renderApp('/approvals/r1')
    const box = await screen.findByRole('checkbox', { name: /Demonstrate the correction loop/ })
    expect(box).toBeDisabled()
    expect(screen.getByText(/Turn it on in Settings/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Approve and generate files/ }))
    await waitFor(() => expect(mock.count('POST', '/api/v1/runs/r1/approve')).toBe(1))
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: '' })
  })
})

describe('Approvals page', () => {
  it('lists waiting plans, selects the first and shows template, fit and planned files', async () => {
    mockApi(base())
    renderApp('/approvals')
    expect(await screen.findByText('Command-line calculator')).toBeInTheDocument()
    expect(screen.getByText('Fits the requirement')).toBeInTheDocument()
    expect(screen.getByText('calculator.py')).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: /Waiting|Approvals/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve and generate files/ })).toBeEnabled()
  })

  it('approves with a note, tracks the job and moves to Execution', async () => {
    const mock = mockApi(base({ 'POST /api/v1/runs/r1/approve': accepted() }))
    renderApp('/approvals/r1')
    await userEvent.type(await screen.findByLabelText(/Note/), 'Looks good')
    await userEvent.click(screen.getByRole('button', { name: /Approve and generate files/ }))
    expect(await screen.findByRole('heading', { name: 'Execution' })).toBeInTheDocument()
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: 'Looks good' })
    expect(await screen.findByText(/Approved\. The Developer is writing the files/)).toBeInTheDocument()
  })

  it('asks for confirmation before rejecting and records the note', async () => {
    const mock = mockApi(base({ 'POST /api/v1/runs/r1/reject': { body: run({ status: 'cancelled', approvals: [{ checkpoint: 'A', decision: 'rejected', time: 't', note: 'no', choice: '' }], actions: { can_approve: false, can_reject: false, can_override: false, disabled_reason: 'This run is not waiting for approval.' } }) } }))
    renderApp('/approvals/r1')
    await userEvent.type(await screen.findByLabelText(/Note/), 'no')
    await userEvent.click(screen.getByRole('button', { name: /Reject plan/ }))
    const dialog = await screen.findByRole('dialog', { name: 'Reject this plan?' })
    expect(mock.count('POST', '/api/v1/runs/r1/reject')).toBe(0)
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reject plan' }))
    expect(await screen.findByText(/Plan rejected\. Nothing was built\./)).toBeInTheDocument()
    expect(mock.lastBody('POST', '/api/v1/runs/r1/reject')).toEqual({ note: 'no' })
  })

  it('shows why approval is unavailable and disables it', async () => {
    mockApi(base({
      'GET /api/v1/runs/r1': { body: run({ actions: { can_approve: false, can_reject: true, can_override: false, disabled_reason: 'No template clearly fits.' } }) },
    }))
    renderApp('/approvals/r1')
    expect(await screen.findByText('Approval is unavailable.')).toBeInTheDocument()
    expect(screen.getByText('No template clearly fits.')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Approve and generate files/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /Reject plan/ })).toBeEnabled()
  })

  it('requires acknowledgement before an override can be sent', async () => {
    const candidates = [{ key: 'calculator', title: 'Command-line calculator', kind: 'CLI', description: 'x' }]
    const mock = mockApi(base({
      'GET /api/v1/runs/r1': { body: run({ actions: { can_approve: false, can_reject: true, can_override: true, disabled_reason: 'Poor fit.' } }) },
      'GET /api/v1/runs/r1/checkpoint': { body: checkpoint({ template: null, candidates, planned_files: [], actions: { can_approve: false, can_reject: true, can_override: true, disabled_reason: 'Poor fit.' } }) },
      'GET /api/v1/runs/r1/checkpoint?override=calculator': { body: checkpoint({ template: null, candidates, planned_files: [], override: { key: 'calculator', title: 'Command-line calculator', consequences: ['The project will be a Command-line calculator, whatever the requirement asks for.'] } }) },
      'POST /api/v1/runs/r1/approve': accepted(),
    }))
    renderApp('/approvals/r1')
    const send = await screen.findByRole('button', { name: 'Override and approve' })
    expect(send).toBeDisabled()
    await userEvent.selectOptions(screen.getByLabelText('Template'), 'calculator')
    expect(await screen.findByText(/whatever the requirement asks for/)).toBeInTheDocument()
    expect(send).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    expect(send).toBeEnabled()
    await userEvent.click(send)
    await screen.findByRole('heading', { name: 'Execution' })
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: '', override: 'calculator', acknowledged: true })
  })

  it('explains a decision that was already made elsewhere', async () => {
    mockApi(base({ 'POST /api/v1/runs/r1/approve': apiError(409, 'not_waiting_for_approval', 'This run is not waiting for approval.', { status: 'completed', decision: 'approved' }) }))
    renderApp('/approvals/r1')
    await userEvent.click(await screen.findByRole('button', { name: /Approve and generate files/ }))
    expect(await screen.findByText('This plan was already decided.')).toBeInTheDocument()
  })

  it('explains a busy run', async () => {
    mockApi(base({ 'POST /api/v1/runs/r1/approve': apiError(409, 'run_busy', 'This run already has an operation in progress.', { job_id: 'j7' }) }))
    renderApp('/approvals/r1')
    await userEvent.click(await screen.findByRole('button', { name: /Approve and generate files/ }))
    expect(await screen.findByText('Someone else is working on this run.')).toBeInTheDocument()
  })

  it('offers Resume (not a second approval) for an approval that did not finish', async () => {
    const mock = mockApi(base({
      'GET /api/v1/runs/r1': { body: run({ approval_pending_resume: true, approvals: [{ checkpoint: 'A', decision: 'approved', time: 't', note: '', choice: '' }] }) },
      'POST /api/v1/runs/r1/approve': accepted(),
    }))
    renderApp('/approvals/r1')
    expect(await screen.findByText('The approval is already recorded.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Reject plan/ })).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Resume generation' }))
    await screen.findByRole('heading', { name: 'Execution' })
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({})
  })

  it('shows an empty state when nothing is waiting', async () => {
    mockApi(base({ 'GET /api/v1/history': { body: history([entry({ run_status: 'completed' })]) } }))
    renderApp('/approvals')
    expect(await screen.findByText("You're all caught up.")).toBeInTheDocument()
  })

  it('shows an already-decided plan as read-only', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: run({ status: 'completed', approvals: [{ checkpoint: 'A', decision: 'approved', time: 't', note: 'ok', choice: '' }], actions: { can_approve: false, can_reject: false, can_override: false, disabled_reason: 'This run is not waiting for approval.' } }) } }))
    renderApp('/approvals/r1')
    expect(await screen.findByText('This plan is completed.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Approve and generate files/ })).not.toBeInTheDocument()
  })
})
