import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { ImportPreview, ImportResult, SnapshotDetail, SnapshotSummary } from '../../api/types'
import { apiError, config, health, history, mockApi, renderApp, type Routes_ } from '../../test/utils'

const summary = (over: Partial<SnapshotSummary> = {}): SnapshotSummary => ({
  purpose: { text: 'A small FastAPI service that records parcel scans.', source: 'README.md', confidence: 'medium' },
  project_types: [{ name: 'Python project', confidence: 'high', evidence: ['pyproject.toml'] }],
  languages: [{ name: 'Python', files: 7, lines: 16, share: 1 }],
  frameworks: [{ name: 'FastAPI', evidence: 'fastapi in pyproject.toml' }],
  entry_points: [{ path: 'shipment/main.py', kind: 'Python main script', evidence: 'has a main block' }],
  config_files: [{ path: 'pyproject.toml', kind: 'Python project settings' }],
  dependency_manifests: [{ path: 'requirements.txt', ecosystem: 'Python', count: 4, names: ['fastapi'], parsed: true }],
  dependency_total: 4,
  structure: [{ path: 'shipment', files: 4, main_language: 'Python', is_package: true }],
  tests: { files: 1, locations: ['tests'], framework: 'unittest' },
  architecture: { summary: ['Python project: 10 text files.'], layers: [], confidence: 'medium', basis: 'file names; no code was run' },
  uncertainty: ['Some files were not read, so this summary is partial: 2 files that look like they contain secrets.'],
  unsupported: { count: 1, by_extension: { '.xyz': 1 } },
  complete: false,
  totals: { files: 10, lines: 31, bytes: 2000 },
  ...over,
})

const preview = (over: Partial<ImportPreview> = {}): ImportPreview => ({
  folder_label: 'shipment-tracking_api', git_repository: true, project_root_ok: true, markers: ['pyproject.toml'], can_accept: true,
  counts: {
    included_files: 10, included_bytes: 2000, excluded_files: 5, excluded_directories: 2,
    by_reason: [{ reason: 'secret_content', label: 'looks like it contains a secret', count: 2 }, { reason: 'sensitive', label: 'credential or key file', count: 1 }],
    skipped_directories: { node_modules: 1, '.git': 1 },
  },
  excluded: [{ path: '.env', reason: 'sensitive', label: 'credential or key file', size: 40, is_dir: false }], excluded_truncated: false,
  violations: [], warnings: ['2 file(s) look like they contain secrets and will not be stored.'],
  limits: { max_files: 2000, max_file_bytes: 262144, max_total_bytes: 26214400, extra_excluded_dirs: [] },
  summary: summary(), preview_token: 'tok_abcdefghijklmnop', existing_project_id: null,
  ...over,
})

const result = (): ImportResult => ({
  project_id: 'p1', project_name: 'Shipment Tracking Api', created: true,
  snapshot: { snapshot_id: 's0123456789a', created_at: '2026-12-16T10:00:00', source_label: 'shipment-tracking_api', file_count: 10, bytes: 2000, excluded_files: 5, manifest_hash: 'abc'.repeat(21) + 'a', current: true },
  counts: preview().counts, summary: summary(),
})

const detail = (ok = true): SnapshotDetail => ({
  project_id: 'p1', snapshot: result().snapshot, counts: preview().counts, excluded: [], limits: preview().limits, summary: summary(),
  files: [{ path: 'README.md', size: 120, sha256: 'a'.repeat(64), lines: 5, language: null }], markers: [], git_repository: true,
  integrity: ok ? { checked: 1, ok: true, problems: [] } : { checked: 1, ok: false, problems: [{ path: 'README.md', problem: 'changed' }] },
})

const projectView = (origin: 'new' | 'imported' = 'imported') => ({
  project_id: 'p1', name: 'Shipment Tracking Api', name_source: 'inferred', status: 'active', origin, description: 'A small FastAPI service.', created_at: 't', updated_at: 't',
  task_count: 0, latest_run_id: null, current_snapshot_id: origin === 'imported' ? 's0123456789a' : null, snapshot_count: origin === 'imported' ? 1 : 0, tasks: [], unreadable_tasks: 0, active_run_id: null,
})

const base = (over: Routes_ = {}): Routes_ => ({
  'GET /api/v1/health': { body: health() }, 'GET /api/v1/config': { body: config() }, 'GET /api/v1/history': { body: history([]) },
  'GET /api/v1/projects': { body: { projects: [], unassigned_run_count: 0 } },
  ...over,
})

describe('Projects page: adding an existing folder', () => {
  it('previews a folder with counts, exclusion reasons, a summary and its uncertainty, then accepts it', async () => {
    const api = mockApi(base({
      'POST /api/v1/projects/import/preview': { body: preview() },
      'POST /api/v1/projects/import': { status: 201, body: result() },
      'GET /api/v1/projects/p1': { body: projectView() },
      'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
      'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: detail() },
    }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), '  C:\\work\\shipment-tracking_api ')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    const panel = await screen.findByLabelText('Import preview')
    expect(within(panel).getByText('shipment-tracking_api')).toBeInTheDocument()
    expect(within(panel).getByText('10')).toBeInTheDocument()
    expect(within(panel).getByRole('table', { name: 'Exclusion reasons' })).toHaveTextContent('looks like it contains a secret')
    expect(within(panel).getByText(/will not be stored/)).toBeInTheDocument()
    expect(within(panel).getByText(/A small FastAPI service/)).toBeInTheDocument()
    expect(within(panel).getByText('This summary is incomplete.')).toBeInTheDocument()
    expect(within(panel).getByText(/this summary is partial/)).toBeInTheDocument()
    expect(api.lastBody('POST', '/api/v1/projects/import/preview')).toEqual({ path: 'C:\\work\\shipment-tracking_api', limits: {} })
    expect(api.count('POST', '/api/v1/projects/import')).toBe(0)   // nothing is accepted by previewing

    await userEvent.type(within(panel).getByLabelText(/Project name/), 'Shipments')
    await userEvent.click(within(panel).getByRole('button', { name: /Accept this snapshot/ }))
    expect(api.lastBody('POST', '/api/v1/projects/import')).toEqual({
      path: 'C:\\work\\shipment-tracking_api', preview_token: 'tok_abcdefghijklmnop', name: 'Shipments', project_id: null, limits: {},
    })
    expect(await screen.findByText('integrity verified (1 files)')).toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Included files' })).toHaveTextContent('README.md')
  })

  it('offers no way to accept a folder over a limit and says why', async () => {
    mockApi(base({ 'POST /api/v1/projects/import/preview': { body: preview({
      can_accept: false, preview_token: null, summary: null,
      violations: [{ code: 'too_many_files', message: 'The folder has more than 2,000 files (found 2,001).', found: 2001, limit: 2000 }],
    }) } }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\big')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    expect(await screen.findByText('This folder is over a limit, so nothing can be imported.')).toBeInTheDocument()
    expect(screen.getByText(/more than 2,000 files/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Accept this snapshot/ })).toBeNull()
  })

  it('sends only the limits the user changed', async () => {
    const api = mockApi(base({ 'POST /api/v1/projects/import/preview': { body: preview() } }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\x')
    await userEvent.click(screen.getByText(/Limits \(defaults/))
    await userEvent.type(screen.getByLabelText('Max files'), '500')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    await screen.findByLabelText('Import preview')
    expect(api.lastBody('POST', '/api/v1/projects/import/preview')).toEqual({ path: 'C:\\x', limits: { max_files: 500 } })
  })

  it('shows a refused path without echoing anything else and keeps the form', async () => {
    mockApi(base({ 'POST /api/v1/projects/import/preview': apiError(422, 'import_path_invalid', 'That folder is your home folder, AETHER\'s own folder, or AETHER\'s runs folder (or contains one), so it cannot be imported.') }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\Users\\me')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    expect(await screen.findByText(/so it cannot be imported/)).toBeInTheDocument()
    expect(screen.getByLabelText('Full path of the project folder')).toHaveValue('C:\\Users\\me')
  })

  it('tells the user to preview again when the folder changed before accepting', async () => {
    mockApi(base({
      'POST /api/v1/projects/import/preview': { body: preview() },
      'POST /api/v1/projects/import': apiError(409, 'import_changed', 'The folder changed after the preview. Preview it again.'),
    }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\x')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    await userEvent.click(await screen.findByRole('button', { name: /Accept this snapshot/ }))
    expect(await screen.findByText(/changed after the preview/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Retry|Try again/i })).toBeInTheDocument()
  })

  it('cancel discards the preview', async () => {
    mockApi(base({ 'POST /api/v1/projects/import/preview': { body: preview() } }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\x')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    await userEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByLabelText('Import preview')).toBeNull())
  })

  it('an already-imported folder says that accepting adds a snapshot, and sends the project id', async () => {
    const api = mockApi(base({
      'POST /api/v1/projects/import/preview': { body: preview({ existing_project_id: 'p1' }) },
      'POST /api/v1/projects/import': { status: 201, body: { ...result(), created: false } },
      'GET /api/v1/projects/p1': { body: projectView() },
      'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
      'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: detail() },
    }))
    renderApp('/projects')
    await userEvent.type(await screen.findByLabelText('Full path of the project folder'), 'C:\\x')
    await userEvent.click(screen.getByRole('button', { name: /Preview/ }))
    expect(await screen.findByText(/adds a new snapshot/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Accept this snapshot/ }))
    await screen.findByText(/integrity verified/)
    expect((api.lastBody('POST', '/api/v1/projects/import') as { project_id: string }).project_id).toBe('p1')
  })
})

describe('Projects page: an imported project', () => {
  const routes = (ok = true) => base({
    'GET /api/v1/projects': { body: { projects: [projectView()], unassigned_run_count: 0 } },
    'GET /api/v1/projects/p1': { body: projectView() },
    'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
    'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: detail(ok) },
  })

  it('lists imported projects with their snapshot count', async () => {
    mockApi(routes())
    renderApp('/projects')
    const link = await screen.findByRole('link', { name: 'Shipment Tracking Api' })
    expect(link).toHaveAttribute('href', '/projects/p1')
    expect(screen.getByText(/1 snapshot$/)).toBeInTheDocument()
  })

  it('shows the snapshot, its manifest and is honest about what AETHER can and cannot change in it', async () => {
    mockApi(routes())
    renderApp('/projects/p1')
    expect(await screen.findByText('integrity verified (1 files)')).toBeInTheDocument()
    expect(screen.getByText(/nothing reaches the project workspace until you approve it/)).toBeInTheDocument()
    expect(screen.getByText(/need an agent that does not exist yet/)).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /s0123456789a \(current\)/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('flags a snapshot whose files no longer match the manifest', async () => {
    mockApi(routes(false))
    renderApp('/projects/p1')
    expect(await screen.findByText('integrity problem')).toBeInTheDocument()
    expect(screen.getByText(/README\.md: changed/)).toBeInTheDocument()
  })

  it('does not show the snapshot section for a project AETHER built', async () => {
    mockApi(base({ 'GET /api/v1/projects/p1': { body: projectView('new') } }))
    renderApp('/projects/p1')
    expect(await screen.findByText('built by AETHER')).toBeInTheDocument()
    expect(screen.queryByText('Snapshots')).toBeNull()
  })
})

const code = (): NonNullable<SnapshotSummary['code']> => ({
  version: 1, files_inspected: 6, source_files: 7, languages_inspected: { Python: 6 },
  not_inspected: [{ language: 'Ruby', files: 1, examples: ['tool.rb'] }], unreadable: [{ path: 'broken.py', reason: 'Python this parser could not read (a syntax error)' }],
  bounded: false, skipped_by_time_budget: 0,
  findings: [
    { statement: 'Defines 2 HTTP routes (FastAPI), for example GET /parcels/{pid}.', basis: 'observed', category: 'api', confidence: null, evidence: [{ path: 'app/api/parcels.py', line: 6 }] },
    { statement: 'Pattern: Layered separation (web layer calls business/data layers).', basis: 'inferred', category: 'pattern', confidence: 'medium', evidence: [{ path: 'app/api/parcels.py', line: 3 }] },
  ],
  functionality: [], frameworks: [], entry_points: [], modules: [], components: [], relationships: [],
  routes: [{ method: 'GET', path: '/parcels/{pid}', handler: 'get_parcel', framework: 'FastAPI', basis: 'observed', evidence: [{ path: 'app/api/parcels.py', line: 6 }] }],
  env_vars: [{ name: 'DATABASE_URL', has_default: true, basis: 'observed', evidence: [{ path: 'app/main.py', line: 8 }] }],
  config_files: [],
  patterns: [{ name: 'Layered separation (web layer calls business/data layers)', basis: 'inferred', confidence: 'medium', reasoning: 'route modules import service folders.', evidence: [{ path: 'app/api/parcels.py', line: 3 }] }],
  uncertainty: [],
})

describe('Projects page: what the code shows', () => {
  it('labels each finding observed or inferred, cites the file, and lists what could not be inspected', async () => {
    mockApi(base({
      'GET /api/v1/projects/p1': { body: projectView() },
      'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
      'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: { ...detail(), summary: summary({ code: code(), purpose: { text: 'Appears to be a web service.', source: 'code analysis', confidence: 'low', basis: 'inferred' } }) } },
    }))
    renderApp('/projects/p1')
    const section = await screen.findByLabelText('What the code shows')
    expect(within(section).getByText(/6 of 7 source files read/)).toBeInTheDocument()
    const observed = within(section).getByText(/Defines 2 HTTP routes/).closest('li') as HTMLElement
    expect(within(observed).getByText('observed')).toBeInTheDocument()
    expect(within(observed).getByText('app/api/parcels.py:6')).toBeInTheDocument()
    const inferred = within(section).getAllByText(/Layered separation/)[0]!.closest('li') as HTMLElement
    expect(within(inferred).getByText('inferred, medium confidence')).toBeInTheDocument()
    expect(within(section).getByText('Not everything could be inspected.')).toBeInTheDocument()
    expect(within(section).getByText(/Ruby: 1 file recognised, content not analysed/)).toBeInTheDocument()
    expect(within(section).getByText(/broken\.py/)).toBeInTheDocument()
    expect(screen.getByText('Inferred from the code, not stated by the project.')).toBeInTheDocument()
  })

  it('says so when a snapshot was accepted before file contents were inspected', async () => {
    mockApi(base({
      'GET /api/v1/projects/p1': { body: projectView() },
      'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
      'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: detail() },
    }))
    renderApp('/projects/p1')
    expect(await screen.findByText(/accepted before the contents of source files were inspected/)).toBeInTheDocument()
  })
})

describe('Projects page: asking about an imported project', () => {
  it('sends the request with the project id and opens the run', async () => {
    const api = mockApi(base({
      'GET /api/v1/projects/p1': { body: projectView() },
      'GET /api/v1/projects/p1/snapshots': { body: { project_id: 'p1', current_snapshot_id: 's0123456789a', snapshots: [result().snapshot] } },
      'GET /api/v1/projects/p1/snapshots/s0123456789a': { body: detail() },
      'POST /api/v1/runs': { status: 202, body: { run_id: 'r1', job_id: 'j1', kind: 'plan', state: 'running', status_url: '/api/v1/jobs/j1', run_url: '/api/v1/runs/r1', instance_id: 'i', project_id: 'p1', project_name: 'x', project_created: false, task_sequence: 1 } },
    }))
    renderApp('/projects/p1')
    await userEvent.click(await screen.findByRole('button', { name: 'Explain this project' }))
    expect(screen.getByText(/original folder is not read/)).toBeInTheDocument()   // the page navigates to the run once the request is accepted, so read the help text first
    await userEvent.click(screen.getByRole('button', { name: 'Ask' }))
    await waitFor(() => expect(api.count('POST', '/api/v1/runs')).toBe(1))
    expect(api.lastBody('POST', '/api/v1/runs')).toEqual({ requirement: 'Explain this project', project_id: 'p1' })
  })

  it('offers no question box for a project AETHER built', async () => {
    mockApi(base({ 'GET /api/v1/projects/p1': { body: projectView('new') } }))
    renderApp('/projects/p1')
    expect(await screen.findByText('built by AETHER')).toBeInTheDocument()
    expect(screen.queryByText('Ask about this project')).toBeNull()
  })
})
