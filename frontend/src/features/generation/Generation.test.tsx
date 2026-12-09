import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { architecture, checkpoint, config, entry, generation, health, history, job, mockApi, models, renderApp, run, type Routes_ } from '../../test/utils'

const EXPENSE = 'Build an expense tracker.'
const offer = (over: Record<string, unknown> = {}) => ({ template_fits: false, recommended: 'generated' as 'template' | 'generated', summary: 'cli app: A command-line expense tracker.', file_count: 3, ...over })
const noTemplate = { template: null, fit: { status: 'no_match', reason: 'No template clearly fits.', evidence: [], hints: [], supported: [], unsupported: [], badge: { label: 'No match', tone: 'fail' as const } }, planned_files: [] }

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() },
  'GET /api/v1/config': { body: config() },
  'GET /api/v1/models': { body: models() },
  'GET /api/v1/history': { body: history([entry({ requirement: EXPENSE })]) },
  ...over,
})

describe('Choosing how the project is built (Planning)', () => {
  it('defaults to a tested template and sends no build method', async () => {
    const mock = mockApi(base({
      'POST /api/v1/runs': { status: 202, body: { run_id: 'r1', job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1', run_url: '/api/v1/runs/r1', instance_id: 'abc' } },
      'GET /api/v1/jobs/j1': { body: job() }, 'GET /api/v1/runs/r1': { body: run() },
    }))
    renderApp('/planning')
    expect(await screen.findByRole('button', { name: /Tested template/ })).toHaveAttribute('aria-pressed', 'true')
    await userEvent.type(screen.getByLabelText('What should be built?'), EXPENSE)
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    await screen.findByText('Clarify the goal')
    expect(mock.lastBody('POST', '/api/v1/runs')).toEqual({ requirement: EXPENSE, planner: 'rule' })
    expect(mock.count('GET', '/api/v1/models')).toBe(0)           // the model is not even asked about
  })

  it('submits build_method generated, shows model readiness, and then the architecture to review', async () => {
    const mock = mockApi(base({
      'POST /api/v1/runs': { status: 202, body: { run_id: 'r1', job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1', run_url: '/api/v1/runs/r1', instance_id: 'abc' } },
      'GET /api/v1/jobs/j1': { body: job() }, 'GET /api/v1/runs/r1': { body: run({ architecture: architecture() }) },
    }))
    renderApp('/planning')
    await userEvent.click(await screen.findByRole('button', { name: /Design and generate with local AI/ }))
    expect(await screen.findByText('The code model is ready.', { exact: false })).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('What should be built?'), EXPENSE)
    await userEvent.click(screen.getByRole('button', { name: /Generate plan/ }))
    expect(await screen.findByRole('heading', { name: 'Architecture' })).toBeInTheDocument()
    expect(screen.getByText('A command-line expense tracker.')).toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Files in the architecture' })).toBeInTheDocument()
    expect(mock.lastBody('POST', '/api/v1/runs')).toEqual({ requirement: EXPENSE, planner: 'rule', build_method: 'generated' })
  })

  it('warns, without blocking, when the code model is not ready', async () => {
    mockApi(base({ 'GET /api/v1/models': { body: models({ code_ready: false, code_message: 'The model qwen2.5-coder:3b is not downloaded. Download it with: ollama pull qwen2.5-coder:3b' }) } }))
    renderApp('/planning')
    await userEvent.click(await screen.findByRole('button', { name: /Design and generate with local AI/ }))
    expect(await screen.findByText('The code model is not ready.')).toBeInTheDocument()
    expect(screen.getByText(/ollama pull qwen2.5-coder:3b/)).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('What should be built?'), EXPENSE)
    expect(screen.getByRole('button', { name: /Generate plan/ })).toBeEnabled()
  })
})

describe('Reviewing and approving a generated plan (Approvals)', () => {
  const review = (over: Routes_ = {}) => base({
    'GET /api/v1/runs/r1': { body: run({ requirement: EXPENSE, architecture: architecture() }) },
    'GET /api/v1/runs/r1/checkpoint': { body: checkpoint({ ...noTemplate, generation: offer() }) },
    'GET /api/v1/jobs/j2': { body: job({ job_id: 'j2', kind: 'approve' }) },
    ...over,
  })
  const accepted = { status: 202, body: { run: run({ approval_pending_resume: true }), job: { job_id: 'j2', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j2' }, instance_id: 'abc' } }

  it('shows the Architect\'s design and the file list before anything is approved', async () => {
    mockApi(review())
    renderApp('/approvals/r1')
    expect(await screen.findByText('A command-line expense tracker.')).toBeInTheDocument()
    const table = screen.getByRole('table', { name: 'Files in the architecture' })
    expect(within(table).getByText('app/core.py')).toBeInTheDocument()
    expect(screen.getByText('Storage:', { exact: false })).toBeInTheDocument()
    expect(await screen.findByText(/No tested template clearly fits this requirement, so the files would be generated/)).toBeInTheDocument()
  })

  it('approves with strategy generated when no template fits, and goes to execution', async () => {
    const mock = mockApi(review({ 'POST /api/v1/runs/r1/approve': accepted }))
    renderApp('/approvals/r1')
    expect(await screen.findByRole('button', { name: 'Tested template' })).toBeDisabled()
    await userEvent.click(await screen.findByRole('button', { name: 'Approve and generate with AI' }))
    await screen.findByRole('heading', { name: 'Execution' })
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: '', strategy: 'generated' })
  })

  it('lets the user keep the tested template when one fits, and says what the fallback is', async () => {
    const mock = mockApi(review({
      'GET /api/v1/runs/r1/checkpoint': { body: checkpoint({ generation: offer({ template_fits: true, recommended: 'template' as const }) }) },
      'POST /api/v1/runs/r1/approve': accepted,
    }))
    renderApp('/approvals/r1')
    const templateButton = await screen.findByRole('button', { name: 'Tested template' })
    expect(templateButton).toHaveAttribute('aria-pressed', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Generate with local AI' }))
    expect(screen.getByText(/the tested template is built instead/)).toBeInTheDocument()
    await userEvent.click(templateButton)
    await userEvent.click(screen.getByRole('button', { name: 'Approve and generate files' }))
    await screen.findByRole('heading', { name: 'Execution' })
    expect(mock.lastBody('POST', '/api/v1/runs/r1/approve')).toEqual({ note: '', strategy: 'template' })
  })

  it('can still reject, which builds nothing', async () => {
    const mock = mockApi(review({ 'POST /api/v1/runs/r1/reject': { body: run({ status: 'cancelled' }) } }))
    renderApp('/approvals/r1')
    await userEvent.click(await screen.findByRole('button', { name: /Reject plan/ }))
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reject plan' }))
    await screen.findByText(/Plan rejected/)
    expect(mock.count('POST', '/api/v1/runs/r1/approve')).toBe(0)
  })

  it('explains that the local AI is busy', async () => {
    mockApi(review({ 'POST /api/v1/runs/r1/approve': { status: 429, body: { error: { code: 'planner_busy', message: 'The local AI planner is already busy.', details: null } } } }))
    renderApp('/approvals/r1')
    await userEvent.click(await screen.findByRole('button', { name: 'Approve and generate with AI' }))
    expect(await screen.findByText('The local AI is busy.')).toBeInTheDocument()
  })

  it('warns when the code model is not ready but allows the attempt', async () => {
    mockApi(review({ 'GET /api/v1/models': { body: models({ code_ready: false, code_message: 'Only 1.2 GB of memory is free and qwen needs about 3.5 GB.' }) } }))
    renderApp('/approvals/r1')
    expect(await screen.findByText('The code model is not ready.')).toBeInTheDocument()
    expect(screen.getByText(/Only 1.2 GB of memory is free/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve and generate with AI' })).toBeEnabled()
  })
})

describe('Generation progress and validation (Execution)', () => {
  const generating = (over = {}) => job({
    job_id: 'j2', kind: 'approve', state: 'running', result: null, finished_at: null, duration_ms: null,
    progress: { stage: 'generating', event_count: 4, last_event: null, steps: run().progress, generation: { stage: 'file', path: 'app/core.py', number: 2, total: 3, detail: 'Writing app/core.py (2 of 3)' } }, ...over,
  })
  const done = (over = {}) => run({
    status: 'completed', project_type: 'generated', architecture: architecture(), generation: generation(),
    files: [{ path: 'README.md', size: 120, sha256: 'a'.repeat(64), author: 'Developer', covers: [], language: 'markdown' }],
    actions: { can_approve: false, can_reject: false, can_override: false, disabled_reason: 'x' }, ...over,
  })
  const routes = (r: ReturnType<typeof run>, j = generating()) => base({
    'GET /api/v1/history': { body: history([entry({ run_status: r.status })]) },
    'GET /api/v1/runs/r1': { body: r }, 'GET /api/v1/jobs/j2': { body: j },
  })

  it('shows which file is being written while the job runs', async () => {
    mockApi(routes(run({ status: 'running', architecture: architecture(), active_job: { job_id: 'j2', kind: 'approve', state: 'running', status_url: '/api/v1/jobs/j2' } })))
    renderApp('/execution/r1?job=j2')
    expect(await screen.findByText('Writing app/core.py (2 of 3)')).toBeInTheDocument()
    expect(screen.getByLabelText('Generation progress').querySelector('progress')).toHaveAttribute('value', '2')
  })

  it('shows a passed validation and says the code was not run', async () => {
    mockApi(routes(done(), generating({ state: 'succeeded', progress: { stage: 'finished', event_count: 5, last_event: null, steps: run().progress, generation: null } })))
    renderApp('/execution/r1?job=j2')
    expect(await screen.findByText('Generation and validation')).toBeInTheDocument()
    expect(screen.getByText('Passed')).toBeInTheDocument()
    expect(screen.getByText('The local language model')).toBeInTheDocument()
    expect(screen.getAllByText(/has not been run/).length).toBeGreaterThan(0)
    expect(screen.getByRole('link', { name: 'README.md' })).toBeInTheDocument()
  })

  it('discloses a fallback to the tested template and why generation failed', async () => {
    const r = done({ project_type: 'calculator', generation: generation({
      strategy: 'template (fallback after failed generation)', fell_back_to_template: true,
      validation: { status: 'failed', model: 'ollama:llama3.2:1b', model_calls: 2, files_checked: null, consistency: null, rejected_attempts: [{ path: 'app/core.py', reason: 'Syntax error on line 1.' }], problems: ['app/core.py: Syntax error on line 1.'], tokens_per_second: null } }) })
    mockApi(routes(r, generating({ state: 'succeeded' })))
    renderApp('/execution/r1?job=j2')
    expect(await screen.findByText('Generation failed, so a tested template was built instead.')).toBeInTheDocument()
    expect(screen.getByText('Failed')).toBeInTheDocument()
    expect(screen.getAllByText(/Syntax error on line 1/).length).toBeGreaterThan(0)
    expect(screen.getByText('A tested template')).toBeInTheDocument()
  })

  it('reports a failed generation honestly when there was no template to fall back on', async () => {
    const r = done({ status: 'failed', project_type: null, files: [], developer_error: 'Generation failed; no files were written.', generation: generation({
      strategy: 'generated', validation: { status: 'failed', model: 'ollama:x', model_calls: 3, files_checked: null, consistency: null, rejected_attempts: [], problems: ['The model failed while writing app/core.py: not downloaded'], tokens_per_second: null } }) })
    mockApi(routes(r, generating({ state: 'succeeded' })))
    renderApp('/execution/r1?job=j2')
    expect(await screen.findByText('The Developer could not complete this project.')).toBeInTheDocument()
    expect(screen.getByText(/The model failed while writing app\/core.py/)).toBeInTheDocument()
    expect(screen.getByText('No files yet')).toBeInTheDocument()
  })
})

describe('Models by role (Settings)', () => {
  it('lists each role\'s models, marks the candidate as not default and shows licenses', async () => {
    mockApi(base({ 'GET /api/v1/planners/ollama/status': { body: { ready: true, message: 'ok', model: 'llama3.2:1b' } } }))
    renderApp('/settings')
    const table = await screen.findByRole('table', { name: 'Registered models' })
    expect(within(table).getByText('qwen2.5-coder:3b')).toBeInTheDocument()
    expect(within(table).getByText('candidate (not default)')).toBeInTheDocument()
    expect(within(table).getByText('Qwen Research License')).toBeInTheDocument()
    expect(within(table).getByText('no (1.9 GB)')).toBeInTheDocument()
    expect(within(table).queryByText(/7b/)).not.toBeInTheDocument()
    expect(screen.getByText('Code model ready')).toBeInTheDocument()
  })
})

describe('Review and test results on the Execution page', () => {
  const finished = (over: Record<string, unknown> = {}) => run({
    status: 'completed', approval_pending_resume: false, files: [{ path: 'app.py', size: 10, covers: [], sha256: 'x', author: 'Developer' } as never], ...over,
  })

  it('shows the review and the test plan the run really has', async () => {
    mockApi(base({
      'GET /api/v1/runs/r1': { body: finished({
        review: { verdict: 'ok', files_reviewed: 1, blockers: 0, majors: 0, minors: 0, findings: [], not_checked: [], source: 'deterministic static analysis' },
        tests: { status: 'unavailable', reason: 'The tests were found but not run: No sandbox is configured (AETHER_SANDBOX is off).', executed: false, framework: 'unittest', command: [],
          passed: 0, failed: 0, skipped: 0, errors: 0, unexecuted: 1, exit_code: null, duration_s: null, tests: [{ id: 'test_a.A.test_x', outcome: 'unexecuted', message: '' }],
          stdout_tail: '', stderr_tail: '', sandbox: null, not_verified: [] },
      }) },
    }))
    renderApp('/execution/r1')
    expect(await screen.findByText('Code review')).toBeInTheDocument()
    expect(screen.getByText('No blocking problems')).toBeInTheDocument()
    expect(screen.getByText('The tests were not run.')).toBeInTheDocument()
    expect(screen.getByText(/Generated code has not been run/)).toBeInTheDocument()
  })

  it('shows no review or test panels for a run that was not verified', async () => {
    mockApi(base({ 'GET /api/v1/runs/r1': { body: finished() } }))
    renderApp('/execution/r1')
    await screen.findByText(/The Developer generated/)
    expect(screen.queryByText('Code review')).toBeNull()
    expect(screen.queryByText('Tests')).toBeNull()
  })
})
