import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { vi } from 'vitest'
import { AppRoutes } from '../app/App'
import type { Architecture, Checkpoint, Config, FileContent, FileList, Generation, Health, HistoryEntry, HistoryList, Job, Models, Run } from '../api/types'
import { JobTrackerProvider } from '../lib/jobTracker'
import { NoticeProvider } from '../lib/notices'

// ---------------------------------------------------------------- a mocked API

export type Handler = (request: { method: string; url: URL; body: unknown }) => { status?: number; body?: unknown }
export type Routes_ = Record<string, Handler | { status?: number; body?: unknown }>

export interface MockApi {
  calls: { method: string; path: string; body: unknown }[]
  count: (method: string, path: string) => number
  lastBody: (method: string, path: string) => unknown
}

/** Replace fetch with an in-memory API. Keys look like "GET /api/v1/health"; the query string is matched when given. */
export function mockApi(routes: Routes_): MockApi {
  const calls: MockApi['calls'] = []
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), 'http://localhost')
    const method = (init?.method ?? 'GET').toUpperCase()
    const body = typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined
    calls.push({ method, path: url.pathname + url.search, body })
    const entry = routes[`${method} ${url.pathname}${url.search}`] ?? routes[`${method} ${url.pathname}`]
    if (!entry) {
      return new Response(JSON.stringify({ error: { code: 'not_found', message: 'No such API resource.', details: null } }), { status: 404 })
    }
    const reply = typeof entry === 'function' ? entry({ method, url, body }) : entry
    const status = reply.status ?? 200
    return status === 204 ? new Response(null, { status }) : new Response(JSON.stringify(reply.body), { status, headers: { 'Content-Type': 'application/json' } })
  }))
  return {
    calls,
    count: (method, path) => calls.filter((call) => call.method === method && call.path === path).length,
    lastBody: (method, path) => [...calls].reverse().find((call) => call.method === method && call.path === path)?.body,
  }
}

export const apiError = (status: number, code: string, message: string, details: unknown = null) => ({
  status, body: { error: { code, message, details } },
})

// ---------------------------------------------------------------- rendering

export function renderApp(route = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0, gcTime: 0, staleTime: 0 } } })
  return render(
    <QueryClientProvider client={client}>
      <NoticeProvider>
        <JobTrackerProvider>
          <MemoryRouter initialEntries={[route]}>
            <AppRoutes />
          </MemoryRouter>
        </JobTrackerProvider>
      </NoticeProvider>
    </QueryClientProvider>,
  )
}

export function renderRoute(path: string, element: ReactElement, route: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, retryDelay: 0, gcTime: 0 } } })
  return render(
    <QueryClientProvider client={client}>
      <NoticeProvider>
        <JobTrackerProvider>
          <MemoryRouter initialEntries={[route]}>
            <Routes><Route path={path} element={element} /></Routes>
          </MemoryRouter>
        </JobTrackerProvider>
      </NoticeProvider>
    </QueryClientProvider>,
  )
}

// ---------------------------------------------------------------- fixtures (shaped by the generated API types)

export const health = (over: Partial<Health> = {}): Health => ({
  status: 'ok', api_version: 'v1', schema_version: 1, read_only: false, writes_enabled: true, instance_id: 'abc123def456', ...over,
})

export const config = (over: Partial<Config> = {}): Config => ({
  planners: [{ key: 'rule', label: 'Rule-based (default)' }, { key: 'ollama', label: 'Local AI: llama3.2:1b (experimental)' }],
  default_planner: 'rule', model: 'llama3.2:1b',
  limits: { requirement_max_chars: 2000, history_max_entries: 25 },
  examples: [{ label: 'CLI calculator', text: 'A command-line calculator for basic arithmetic' }],
  locations: { runs: '~/AETHER-projects', history: '.aether/history.json', runs_folder_valid: true },
  warnings: [], writes_enabled: true, ...over,
})

export const entry = (over: Partial<HistoryEntry> = {}): HistoryEntry => ({
  ai_generated: false, context_state: 'ok', entry_id: 'e1', fallback_reason: null, features: [], file_count: null,
  planner_name: 'RuleBasedPlanner', requirement: 'A command-line calculator for basic arithmetic', run_id: 'r1',
  run_status: 'awaiting_approval', started_at: '2026-12-01T10:00:00', step_count: 8, ...over,
})

export const history = (entries: HistoryEntry[] = [entry()]): HistoryList => ({ entries, file_state: 'ok', max_entries: 25, problems: [] })

export const run = (over: Partial<Run> = {}): Run => ({
  source: 'run', run_id: 'r1', entry_id: null, context_state: 'ok', status: 'awaiting_approval',
  requirement: 'A command-line calculator for basic arithmetic', started_at: '2026-12-01T10:00:00', duration_ms: null,
  ok: true, error: null, error_details: null, developer_error: null,
  brief: { requirement: 'A command-line calculator for basic arithmetic', features: [{ key: 'cli', label: 'Command line' }] },
  plan: {
    planner_name: 'RuleBasedPlanner', ai_generated: false,
    steps: [
      { number: 1, phase: 'Requirements', description: 'Clarify the goal', origin: null },
      { number: 2, phase: 'Design', description: 'Design the modules', origin: 'Feature: command line' },
    ],
    phases: [{ name: 'Requirements', step_numbers: [1] }, { name: 'Design', step_numbers: [2] }],
  },
  ai_generated: false, fallback_reason: null, project_type: 'cli', template_title: null,
  progress: [
    { title: 'Requirement', status: 'done', detail: '1 feature' }, { title: 'Plan', status: 'done', detail: '2 steps' },
    { title: 'Approval', status: 'current', detail: 'Waiting for you' }, { title: 'Generated files', status: 'pending', detail: '' },
  ],
  events: [
    { time: '2026-12-01T10:00:00', agent: 'Manager', action: 'Understand requirement', status: 'done', detail: '1 feature detected', duration_ms: null },
    { time: '2026-12-01T10:00:01', agent: 'Planner', action: 'Build development plan', status: 'done', detail: '2 steps', duration_ms: 3 },
  ],
  approvals: [], notes: {}, files: [], workspace: null,
  actions: { can_approve: true, can_reject: true, can_override: false, disabled_reason: null },
  warnings: [], stages: null, manager_log: null, active_job: null, approval_pending_resume: false, stale: false,
  architecture: null, generation: null, review: null, tests: null, messages: [], tasks: [], agent_states: [], handoffs: [], documentation: null, revisions: 0, ...over,
})

export const architecture = (over: Partial<Architecture> = {}): Architecture => ({
  app_type: 'cli_app', summary: 'A command-line expense tracker.', language: 'Python', stack: ['Python', 'unittest'],
  modules: ['app.core', 'app.storage'], entities: [{ name: 'Expense', fields: ['description', 'amount'] }], endpoints: [],
  files: [{ path: 'main.py', purpose: 'Entry point' }, { path: 'app/core.py', purpose: 'Expense logic' }, { path: 'README.md', purpose: 'Documentation' }],
  dependencies: [], decisions: [{ topic: 'Storage', choice: 'JSON file', reason: 'No database needed.' }],
  source: 'ollama:llama3.2:1b', fallback_reason: null, data_model: null, data_model_note: '', data_model_generation: null, requirement_coverage: null, ...over,
})

export const generation = (over: Partial<Generation> = {}): Generation => ({
  strategy: 'generated', requested: 'generated', fell_back_to_template: false,
  validation: { status: 'passed', model: 'ollama:llama3.2:1b', model_calls: 4, files_checked: 3, consistency: 'passed', rejected_attempts: [], problems: [], tokens_per_second: 7.5 },
  ...over,
})

export const models = (over: Partial<Models> = {}): Models => ({
  ollama_reachable: true, free_ram_gb: 5.2, code_ready: true, code_message: 'llama3.2:1b is downloaded and enough memory is free.', config_error: null,
  models: [
    { role: 'planner', tag: 'llama3.2:1b', status: 'baseline', is_default: true, in_use: true, num_ctx: 2048, max_output_tokens: 900, min_free_ram_gb: 1.5, download_gb: 1.3, license_name: 'Llama 3.2 Community License', license_note: 'x', installed: true },
    { role: 'code', tag: 'llama3.2:1b', status: 'baseline', is_default: true, in_use: true, num_ctx: 4096, max_output_tokens: 1500, min_free_ram_gb: 1.5, download_gb: 1.3, license_name: 'Llama 3.2 Community License', license_note: 'x', installed: true },
    { role: 'code', tag: 'qwen2.5-coder:3b', status: 'candidate', is_default: false, in_use: false, num_ctx: 8192, max_output_tokens: 2000, min_free_ram_gb: 3.5, download_gb: 1.9, license_name: 'Qwen Research License', license_note: 'x', installed: false },
  ], ...over,
})

export const checkpoint = (over: Partial<Checkpoint> = {}): Checkpoint => ({
  run_id: 'r1', available: true, reason: null, status: 'awaiting_approval', awaiting_approval: true,
  template: { key: 'calculator', title: 'Command-line calculator', kind: 'CLI', description: 'Python CLI' },
  fit: { status: 'fits', reason: 'The requirement names the project type.', evidence: ['Names the project type: calculator'], hints: [], supported: [], unsupported: [], badge: { label: 'Fits the requirement', tone: 'ok' } },
  planned_files: [{ path: 'calculator.py', covers: [2] }, { path: 'README.md', covers: [] }],
  uncovered_steps: [], candidates: [], override: null, generation: null,
  actions: { can_approve: true, can_reject: true, can_override: false, disabled_reason: null }, ...over,
})

export const job = (over: Partial<Job> = {}): Job => ({
  job_id: 'j1', kind: 'plan', state: 'succeeded', run_id: 'r1', instance_id: 'abc123def456', created_at: '2026-12-01T10:00:00',
  started_at: '2026-12-01T10:00:00', finished_at: '2026-12-01T10:00:02', duration_ms: 2000,
  progress: { stage: 'finished', event_count: 3, last_event: { agent: 'Manager', action: 'Checkpoint A', status: 'waiting' }, steps: run().progress, generation: null },
  result: { run_status: 'awaiting_approval', ok: true, ai_generated: false, fallback_reason: null, files_count: null, warnings: [] }, error: null, ...over,
})

export const fileList = (over: Partial<FileList> = {}): FileList => ({
  run_id: 'r1', workspace: { display_path: '~/AETHER-projects/r1/workspace', exists: true },
  files: [
    { path: 'calculator.py', size: 812, sha256: 'a'.repeat(64), author: 'Developer', covers: [2], language: 'python' },
    { path: 'tests/test_calculator.py', size: 400, sha256: 'b'.repeat(64), author: 'Developer', covers: [], language: 'python' },
  ], ...over,
})

export const fileContent = (over: Partial<FileContent> = {}): FileContent => ({
  path: 'calculator.py', language: 'python', size: 812, sha256: 'a'.repeat(64), current_sha256: 'a'.repeat(64),
  changed: false, missing: false, content: 'def add(a, b):\n    return a + b\n', ...over,
})
