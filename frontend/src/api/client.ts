import type {
  AgentsDirectory, RunTrace, ApproveAccepted, ApproveBody, Checkpoint, Config, CreateRunBody, FileContent, FileList, Health, HistoryList, Job,
  Models, OllamaStatus, RejectBody, Run, RunAccepted,
} from './types'

/** Every request to the AETHER API goes through this file. Paths are relative: the Vite server proxies /api to the API. */
export const API_BASE = '/api/v1'
const DEFAULT_TIMEOUT_MS = 30_000

/** A failed request. `status` 0 means the API could not be reached (or timed out); otherwise it is the HTTP status. */
export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly details: unknown

  constructor(status: number, code: string, message: string, details: unknown = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.details = details
  }

  get unreachable(): boolean {
    return this.status === 0
  }
}

interface RequestOptions {
  method?: 'GET' | 'POST' | 'DELETE'
  body?: unknown
  signal?: AbortSignal
  timeoutMs?: number
}

async function parseError(response: Response): Promise<ApiError> {
  let code = 'http_error'
  let message = `The request failed (HTTP ${response.status}).`
  let details: unknown = null
  try {
    const payload = (await response.json()) as { error?: { code?: string; message?: string; details?: unknown } }
    if (payload.error) {
      code = payload.error.code ?? code
      message = payload.error.message ?? message
      details = payload.error.details ?? null
    }
  } catch {
    /* not JSON: keep the generic message */
  }
  return new ApiError(response.status, code, message, details)
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, signal, timeoutMs = DEFAULT_TIMEOUT_MS } = options
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(new DOMException('timeout', 'TimeoutError')), timeoutMs)
  signal?.addEventListener('abort', () => controller.abort(signal.reason), { once: true })
  try {
    const response = await fetch(`${API_BASE}${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller.signal,
    })
    if (!response.ok) throw await parseError(response)
    if (response.status === 204) return undefined as T
    return (await response.json()) as T
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (signal?.aborted) throw error // the caller cancelled (for example, a query that is no longer needed)
    if (controller.signal.aborted) {
      throw new ApiError(0, 'timeout', 'The AETHER API did not answer in time.')
    }
    throw new ApiError(0, 'unreachable', 'The AETHER API could not be reached. Is it running on port 8765?')
  } finally {
    clearTimeout(timer)
  }
}

const enc = encodeURIComponent

export const api = {
  health: (signal?: AbortSignal) => request<Health>('/health', { signal }),
  agents: (run?: string | null, signal?: AbortSignal) => request<AgentsDirectory>(run ? `/agents?run=${enc(run)}` : '/agents', { signal, timeoutMs: 45_000 }),
  config: (signal?: AbortSignal) => request<Config>('/config', { signal }),
  models: (signal?: AbortSignal) => request<Models>('/models', { signal, timeoutMs: 15_000 }),
  ollamaStatus: (signal?: AbortSignal) => request<OllamaStatus>('/planners/ollama/status', { signal, timeoutMs: 15_000 }),
  history: (signal?: AbortSignal) => request<HistoryList>('/history', { signal }),
  historyEntry: (entryId: string, signal?: AbortSignal) => request<Run>(`/history/${enc(entryId)}`, { signal }),
  clearHistory: () => request<void>('/history', { method: 'DELETE' }),
  run: (runId: string, signal?: AbortSignal) => request<Run>(`/runs/${enc(runId)}`, { signal }),
  trace: (runId: string, signal?: AbortSignal) => request<RunTrace>(`/runs/${enc(runId)}/trace`, { signal }),
  checkpoint: (runId: string, override?: string | null, signal?: AbortSignal) =>
    request<Checkpoint>(`/runs/${enc(runId)}/checkpoint${override ? `?override=${enc(override)}` : ''}`, { signal }),
  files: (runId: string, signal?: AbortSignal) => request<FileList>(`/runs/${enc(runId)}/files`, { signal }),
  fileContent: (runId: string, path: string, signal?: AbortSignal) =>
    request<FileContent>(`/runs/${enc(runId)}/files/content?path=${enc(path)}`, { signal }),
  planDownloadUrl: (runId: string) => `${API_BASE}/runs/${enc(runId)}/plan.md`,
  job: (jobId: string, signal?: AbortSignal) => request<Job>(`/jobs/${enc(jobId)}`, { signal }),
  createRun: (body: CreateRunBody) => request<RunAccepted>('/runs', { method: 'POST', body }),
  approve: (runId: string, body: ApproveBody) =>
    request<ApproveAccepted>(`/runs/${enc(runId)}/approve`, { method: 'POST', body }),
  reject: (runId: string, body: RejectBody) => request<Run>(`/runs/${enc(runId)}/reject`, { method: 'POST', body }),
}
