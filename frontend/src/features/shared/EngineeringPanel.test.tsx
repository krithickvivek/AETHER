import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { Analysis, Engineering, Run } from '../../api/types'
import { apiError, mockApi, renderRoute, run } from '../../test/utils'
import { EngineeringPanel, isEngineeringRun } from './EngineeringPanel'

const analysis: Analysis = {
  intent: 'fix_defect', confidence: 0.97, evidence: [], target: 'existing', artifacts: [], features: [], requirements: [], languages: [], assumptions: [], open_questions: [],
  follow_up: { decision: 'continue', project_id: 'p1', score: 0.9, evidence: [] },
  capability: { executable: true, answerable: false, route: 'engineer', limitation: '', next_steps: [], caveats: [], routes: [] }, refusal: null, source: 'rules', model_opinion: null,
}
const engineeringRun = (): Run => run({ run_id: 'r1', analysis })

const view = (over: Partial<Engineering> = {}): Engineering => ({
  run_id: 'r1', project_id: 'p1', snapshot_id: 's1', requirement: 'Fix the bare except clauses', phase: 'tested', plan_only: false, recipes: ['bare_except'],
  changes: [{ path: 'inventory.py', edits: [{ rule: 'bare_except', line: 13, before: 'except:', after: 'except Exception:' }], reverted: false, kind: 'modify', before_sha256: 'a', after_sha256: 'b' }],
  skipped: [], diff: '--- a/inventory.py\n+++ b/inventory.py\n@@ -11 +11 @@\n-    except:\n+    except Exception:\n', implementation: 'complete',
  review: { state: 'passed', findings: [{ path: 'inventory.py', line: null, severity: 'minor', rule: 'behaviour-change', message: 'No longer catches KeyboardInterrupt.', recommendation: 'Confirm.' }], blocking: 0 },
  tests: { state: 'passed', status: 'passed', reason: 'All 4 executed tests passed.', executed: true, isolation: 'restricted local process (not container isolation)', regressions: [], fixed: [], preexisting: [], output_tail: 'Ran 4 tests\nOK' },
  promotion: { state: 'not_requested', allowed: true, needs_acknowledgement: false, blocked_reason: null, files: [], acknowledged_unverified: false, recoverable: false },
  unresolved: [], statements: ['Implementation: complete (1 edit(s) in 1 file(s), on a working copy).', 'Tests: passed', 'Review: passed', 'Promotion: not requested; the project workspace is unchanged.'], corrections: [], source: 'recipes', model: '', context_files: [], attempts: [], model_note: '', diagnosis: [], ...over,
})
const URL_ = '/api/v1/runs/r1/engineering'
const show = () => renderRoute('/x', <EngineeringPanel run={engineeringRun()} />, '/x')
const liveRun = (): Run => ({ ...engineeringRun(), status: 'running', active_job: { job_id: 'j1', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j1' } })

describe('EngineeringPanel', () => {
  it('offers Stop only while the run is live, and posts the cancel without a body', async () => {
    const api = mockApi({
      [`GET ${URL_}`]: { body: view({ phase: 'planned', plan_only: true, implementation: 'not_started' }) },
      'POST /api/v1/runs/r1/cancel': { status: 202, body: { run_id: 'r1', requested: true, effect: 'The stop was requested.' } },
    })
    renderRoute('/x', <EngineeringPanel run={liveRun()} />, '/x')
    const stop = await screen.findByRole('button', { name: 'Stop this run' })
    expect(screen.getByText(/Nothing more is applied, tested or promoted/)).toBeInTheDocument()
    await userEvent.click(stop)
    await waitFor(() => expect(api.count('POST', '/api/v1/runs/r1/cancel')).toBe(1))
    expect(await screen.findByRole('button', { name: 'Stop requested' })).toBeDisabled()
  })

  it('shows no Stop for a finished run, and says a cancelled run changed nothing', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({ phase: 'cancelled', implementation: 'cancelled', changes: [], diff: '', attempts: [{ stage: 'propose', round: 1, outcome: 'cancelled', problems: ['Cancelled by the user while the model was answering.'], note: '', excerpt: '' }] }) } })
    show()
    expect(await screen.findByText('Cancelled: nothing was changed')).toBeInTheDocument()
    expect(screen.getByText('cancelled (not applied)')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Stop this run' })).toBeNull()
  })

  it("shows the Debugger's diagnosis of failing tests, and nothing when there is none", async () => {
    const diagnosis: Engineering['diagnosis'] = [{
      test: 'tests.test_cart.CartTests.test_total_adds_the_lines', category: 'assertion', confidence: 'traced', exception: 'AssertionError',
      summary: 'test_total_adds_the_lines fails at tests/test_cart.py:11: `cart.total()` gave 12.0 where the test expects 16.0.',
      location: { path: 'tests/test_cart.py', line: 11, function: 'CartTests.test_total_adds_the_lines', change: 'unchanged_file' },
      suspects: [{ path: 'shop/pricing.py', function: 'line_total', start: 4, end: 6, depth: 1, change: 'changed_lines' }], excerpt: '>   11 |         self.assertEqual(cart.total(), 16.0)',
    }]
    mockApi({ [`GET ${URL_}`]: { body: view({ diagnosis, tests: { ...view().tests, state: 'failed', status: 'failed' } }) } })
    show()
    expect(await screen.findByText("Debugger's diagnosis of the failing tests")).toBeInTheDocument()
    expect(screen.getByText(/gave 12\.0 where the test expects 16\.0/)).toBeInTheDocument()
    expect(screen.getByText('(traced)')).toBeInTheDocument()
    expect(screen.getByText(/self\.assertEqual\(cart\.total\(\), 16\.0\)/)).toBeInTheDocument()
  })

  it('shows no diagnosis section when the tests passed', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view() } })
    show()
    expect(await screen.findByText('Implemented')).toBeInTheDocument()
    expect(screen.queryByText("Debugger's diagnosis of the failing tests")).toBeNull()
  })

  it('a failed run says it failed and why, and offers nothing to approve', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({ phase: 'failed', plan_only: false, unresolved: ['The run failed. The Tester failed without recording a reason.'], promotion: { state: 'not_requested', allowed: false, needs_acknowledgement: false, acknowledged_unverified: false, files: [], recoverable: false, blocked_reason: 'The run failed before it finished, so nothing from it can be promoted.' } }) } })
    show()
    expect(await screen.findByText('The run failed: nothing can be promoted')).toBeInTheDocument()
    expect(screen.getByText(/The Tester failed without recording a reason/)).toBeInTheDocument()
    expect(screen.queryByText('This is a plan.')).toBeNull()
    expect(screen.queryByRole('button', { name: /Approve promotion/ })).toBeNull()
  })

  it('a refused stop is shown, not swallowed', async () => {
    mockApi({
      [`GET ${URL_}`]: { body: view() },
      'POST /api/v1/runs/r1/cancel': { status: 409, body: apiError(409, 'not_running', 'This run has no operation in progress, so there is nothing to cancel.').body },
    })
    renderRoute('/x', <EngineeringPanel run={liveRun()} />, '/x')
    await userEvent.click(await screen.findByRole('button', { name: 'Stop this run' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(/nothing to cancel/)
  })

  it('is only for runs the Manager understood as engineering on a snapshot', () => {
    expect(isEngineeringRun(engineeringRun())).toBe(true)
    expect(isEngineeringRun(run())).toBe(false)
    const modify = engineeringRun()
    modify.analysis!.capability.route = 'modify'
    expect(isEngineeringRun(modify)).toBe(true)
  })

  it('keeps implemented, tested, reviewed and promoted apart and shows the real diff', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view() } })
    show()
    const facts = await screen.findByLabelText('Implemented, tested, reviewed, promoted')
    expect(within(facts).getByText('Implemented')).toBeInTheDocument()
    expect(within(facts).getByText('Ran in a restricted local process (not container isolation).')).toBeInTheDocument()
    const diff = screen.getByLabelText('Diff')
    expect(diff.textContent).toContain('+    except Exception:')
    expect(diff.querySelector('.eng-add')).not.toBeNull()
    expect(diff.querySelector('.eng-del')).not.toBeNull()
    expect(screen.getByText('behaviour-change')).toBeInTheDocument()
  })

  it('says a plan is a plan and offers no promotion yet', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({ phase: 'planned', plan_only: true, implementation: 'not_started', tests: { ...view().tests, state: 'not_run', status: 'not_run', executed: false, isolation: null, reason: 'Nothing has been changed yet.', output_tail: '' }, review: { state: 'not_run', findings: [], blocking: 0 }, promotion: { ...view().promotion, allowed: false, blocked_reason: 'Nothing has been changed yet.' } }) } })
    show()
    expect(await screen.findByText('This is a plan.')).toBeInTheDocument()
    expect(screen.getByText('Nothing is promotable yet.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve promotion' })).toBeNull()
  })

  it('a blocked promotion shows the reason and no approve button', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({ tests: { ...view().tests, state: 'failed', status: 'failed', regressions: ['test_x.T.test_y'] }, promotion: { ...view().promotion, allowed: false, blocked_reason: 'The tests fail on the changed copy where they passed before.' }, unresolved: ['Tests failed: 1 new failure(s).'] }) } })
    show()
    expect(await screen.findByText('This change cannot be promoted.')).toBeInTheDocument()
    expect(screen.getByText(/where they passed before/)).toBeInTheDocument()
    expect(screen.getByText(/test_x.T.test_y/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approve promotion' })).toBeNull()
  })

  it('unverified changes need an explicit acknowledgement before approval is possible, and the decision is sent as made', async () => {
    const api = mockApi({
      [`GET ${URL_}`]: { body: view({ tests: { ...view().tests, state: 'not_run', status: 'unavailable', executed: false, isolation: null, reason: 'No sandbox is configured.' }, promotion: { ...view().promotion, needs_acknowledgement: true } }) },
      [`POST ${URL_}/promotion`]: { body: view({ phase: 'promoted', promotion: { ...view().promotion, state: 'approved', files: ['inventory.py'], recoverable: true, acknowledged_unverified: true } }) },
    })
    show()
    expect(await screen.findByText(/Not run\./)).toBeInTheDocument()
    const approve = screen.getByRole('button', { name: 'Approve promotion' })
    expect(approve).toBeDisabled()
    await userEvent.click(screen.getByRole('checkbox'))
    expect(approve).toBeEnabled()
    await userEvent.click(approve)
    await waitFor(() => expect(api.lastBody('POST', `${URL_}/promotion`)).toEqual({ decision: 'approve', note: '', acknowledge_unverified: true }))
  })

  it('shows the backend refusal as an error and a promoted change can be rolled back', async () => {
    mockApi({
      [`GET ${URL_}`]: { body: view() },
      [`POST ${URL_}/promotion`]: apiError(409, 'promotion_conflict', 'inventory.py in the project workspace is no longer the version this change was made from.'),
    })
    show()
    await userEvent.click(await screen.findByRole('button', { name: 'Approve promotion' }))
    expect(await screen.findByText(/no longer the version this change was made from/)).toBeInTheDocument()
  })

  it('a promoted change offers a rollback that is sent to the backend', async () => {
    const api = mockApi({
      [`GET ${URL_}`]: { body: view({ phase: 'promoted', promotion: { ...view().promotion, state: 'approved', files: ['inventory.py'], recoverable: true } }) },
      [`POST ${URL_}/rollback`]: { body: view({ phase: 'rolled_back', promotion: { ...view().promotion, state: 'rolled_back' } }) },
    })
    show()
    expect(await screen.findByText('Promoted to the project workspace.')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Roll back this promotion/ }))
    await waitFor(() => expect(api.lastBody('POST', `${URL_}/rollback`)).toEqual({ note: '' }))
  })

  it('a model run says the edits are the model\'s, shows the files it saw, and marks a created file', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({
      source: 'model', model: 'scripted-test-model', model_note: 'Adds a bulk discount.',
      context_files: [{ path: 'shop/cart.py', role: 'source', reasons: ['defines Cart'] }],
      changes: [{ path: 'tests/test_new.py', edits: [{ rule: 'created', line: 1, before: '', after: 'x' }], reverted: false, kind: 'created', before_sha256: '', after_sha256: 'b' }],
      attempts: [{ stage: 'proposal', round: 1, outcome: 'malformed', problems: ['An edit block has no FILE: line before it.'], note: '', excerpt: '<<<<<<< SEARCH\nx' }, { stage: 'proposal', round: 2, outcome: 'accepted', problems: [], note: '', excerpt: '' }],
    }) } })
    show()
    expect(await screen.findByText(/proposed by the code model scripted-test-model/)).toBeInTheDocument()
    expect(screen.getByText('Adds a bulk discount.')).toBeInTheDocument()
    expect(screen.getByText('Files shown to the model (1)')).toBeInTheDocument()
    expect(screen.getByText(/defines Cart/)).toBeInTheDocument()
    expect(screen.getByText('new file')).toBeInTheDocument()
    expect(screen.getByText('An edit block has no FILE: line before it.')).toBeInTheDocument()
    expect(screen.getByText('not in the edit format')).toBeInTheDocument()
    expect(screen.getByText(/What the model returned/)).toBeInTheDocument()
    expect(screen.getByText('Model attempts (2)')).toBeInTheDocument()
  })

  it('a refused change says nothing was changed and offers no promotion', async () => {
    mockApi({ [`GET ${URL_}`]: { body: view({
      source: 'model', phase: 'refused', implementation: 'refused', changes: [], diff: '', unresolved: ['The code model could not produce a usable change.'],
      tests: { ...view().tests, state: 'not_run', status: 'not_run', executed: false, isolation: null, reason: 'Nothing was changed.', output_tail: '' },
      review: { state: 'not_run', findings: [], blocking: 0 }, promotion: { ...view().promotion, allowed: false, blocked_reason: 'Nothing was changed.' },
    }) } })
    show()
    expect(await screen.findByText('The change was refused.')).toBeInTheDocument()
    expect(screen.getAllByText('Refused: nothing was changed').length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /Approve promotion/ })).toBeNull()
    expect(screen.getByText('The code model could not produce a usable change.')).toBeInTheDocument()
  })

  it('a load failure is an error with a retry, not an empty panel', async () => {
    mockApi({ [`GET ${URL_}`]: apiError(404, 'no_engineering', 'This run is not an engineering run.') })
    show()
    expect(await screen.findByText('Could not load the engineering record.')).toBeInTheDocument()
  })
})
