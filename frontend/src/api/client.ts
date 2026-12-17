import type {
  AgentsDirectory, RunTrace, ApproveAccepted, ApproveBody, CancelAccepted, Checkpoint, Config, CreateRunBody, FileContent, FileList, Health, HistoryList, Job,
  Models, OllamaStatus, SnapshotContext, Conversation, PostMessageBody, PostMessageResult, Engineering, PromotionBody, RollbackBody, RoomName, ProjectDetail, ProjectList, ImportBody, ImportPreview, ImportPreviewBody, ImportResult, SnapshotDetail, SnapshotList, RejectBody, Run, RunAccepted, VerificationMode, VerificationSettings,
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
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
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
  projects: (signal?: AbortSignal) => request<ProjectList>('/projects', { signal }),
  project: (id: string, signal?: AbortSignal) => request<ProjectDetail>(`/projects/${encodeURIComponent(id)}`, { signal }),
  previewImport: (body: ImportPreviewBody) => request<ImportPreview>('/projects/import/preview', { method: 'POST', body, timeoutMs: 120_000 }),
  importProject: (body: ImportBody) => request<ImportResult>('/projects/import', { method: 'POST', body, timeoutMs: 120_000 }),
  conversation: (projectId: string, room: RoomName, events: boolean, signal?: AbortSignal) =>
    request<Conversation>(`/projects/${enc(projectId)}/conversation?room=${room}&events=${events}&limit=1500`, { signal, timeoutMs: 30_000 }),
  engineering: (runId: string, signal?: AbortSignal) => request<Engineering>(`/runs/${enc(runId)}/engineering`, { signal, timeoutMs: 30_000 }),
  decidePromotion: (runId: string, body: PromotionBody) => request<Engineering>(`/runs/${enc(runId)}/engineering/promotion`, { method: 'POST', body, timeoutMs: 30_000 }),
  rollbackPromotion: (runId: string, body: RollbackBody) => request<Engineering>(`/runs/${enc(runId)}/engineering/rollback`, { method: 'POST', body, timeoutMs: 30_000 }),
  postMessage: (projectId: string, body: PostMessageBody) => request<PostMessageResult>(`/projects/${enc(projectId)}/messages`, { method: 'POST', body, timeoutMs: 30_000 }),
  snapshots: (projectId: string, signal?: AbortSignal) => request<SnapshotList>(`/projects/${enc(projectId)}/snapshots`, { signal }),
  snapshot: (projectId: string, snapshotId: string, signal?: AbortSignal) =>
    request<SnapshotDetail>(`/projects/${enc(projectId)}/snapshots/${enc(snapshotId)}`, { signal, timeoutMs: 60_000 }),
  verification: (signal?: AbortSignal) => request<VerificationSettings>('/settings/verification', { signal }),
  setVerification: (value: VerificationMode) => request<VerificationSettings>('/settings/verification', { method: 'PUT', body: { value } }),
  config: (signal?: AbortSignal) => request<Config>('/config', { signal }),
  models: (signal?: AbortSignal) => request<Models>('/models', { signal, timeoutMs: 15_000 }),
  ollamaStatus: (signal?: AbortSignal) => request<OllamaStatus>('/planners/ollama/status', { signal, timeoutMs: 15_000 }),
  history: (signal?: AbortSignal) => request<HistoryList>('/history', { signal }),
  historyEntry: (entryId: string, signal?: AbortSignal) => request<Run>(`/history/${enc(entryId)}`, { signal }),
  clearHistory: () => request<void>('/history', { method: 'DELETE' }),
  run: (runId: string, signal?: AbortSignal) => request<Run>(`/runs/${enc(runId)}`, { signal }),
  trace: (runId: string, signal?: AbortSignal) => request<RunTrace>(`/runs/${enc(runId)}/trace`, { signal }),
  snapshotContext: (runId: string, signal?: AbortSignal) => request<SnapshotContext>(`/runs/${enc(runId)}/snapshot-context`, { signal, timeoutMs: 60_000 }),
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
  cancelRun: (runId: string) => request<CancelAccepted>(`/runs/${enc(runId)}/cancel`, { method: 'POST' }),
  reject: (runId: string, body: RejectBody) => request<Run>(`/runs/${enc(runId)}/reject`, { method: 'POST', body }),
}
