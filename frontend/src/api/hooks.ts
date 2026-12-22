import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from './client'
import { isTerminal } from './types'
import type { PostMessageBody, PromotionBody, RollbackBody, RoomName, ApproveBody, CreateRunBody, ImportBody, ImportPreviewBody, Job, RejectBody, Run, VerificationMode } from './types'

/** Server state lives in TanStack Query. Polling is on only while something is actually in progress. */
export const keys = {
  health: ['health'] as const,
  agents: (run: string | null) => ['agents', run] as const,
  config: ['config'] as const,
  ollama: ['ollama'] as const,
  models: ['models'] as const,
  verification: ['verification'] as const,
  projects: ['projects'] as const,
  project: (id: string) => ['project', id] as const,
  snapshots: (id: string) => ['snapshots', id] as const,
  snapshot: (id: string, snapshot: string) => ['snapshot', id, snapshot] as const,
  history: ['history'] as const,
  historyEntry: (id: string) => ['history', id] as const,
  run: (id: string) => ['run', id] as const,
  trace: (id: string) => ['trace', id] as const,
  checkpoint: (id: string, override: string | null) => ['checkpoint', id, override] as const,
  files: (id: string) => ['files', id] as const,
  file: (id: string, path: string) => ['file', id, path] as const,
  job: (id: string) => ['job', id] as const,
}

const noRetryOn4xx = (failures: number, error: Error): boolean =>
  !(error instanceof ApiError && error.status >= 400 && error.status < 500) && failures < 2

export const POLL_FAST_MS = 800
export const POLL_RUN_MS = 1500
export const POLL_IDLE_MS = 10_000

export const useHealth = () =>
  useQuery({ queryKey: keys.health, queryFn: ({ signal }) => api.health(signal), refetchInterval: 15_000, retry: false })

export const useAgents = (run: string | null = null) =>
  useQuery({ queryKey: keys.agents(run), queryFn: ({ signal }) => api.agents(run, signal), staleTime: 10_000, refetchInterval: 30_000, retry: noRetryOn4xx })

export const useConfig = () =>
  useQuery({ queryKey: keys.config, queryFn: ({ signal }) => api.config(signal), staleTime: 60_000, retry: noRetryOn4xx })

export const useProjects = () =>
  useQuery({ queryKey: keys.projects, queryFn: ({ signal }) => api.projects(signal), staleTime: 5_000, retry: noRetryOn4xx })

/** A project's conversation (one room). Polled only while something of the project is in progress, or right after the person posted. */
export const useConversation = (projectId: string | undefined, room: RoomName, events: boolean, live: boolean) =>
  useQuery({
    queryKey: ['conversation', projectId ?? '', room, events], queryFn: ({ signal }) => api.conversation(projectId as string, room, events, signal),
    enabled: Boolean(projectId), staleTime: 1_000, refetchInterval: live ? POLL_RUN_MS : false, retry: noRetryOn4xx,
  })

/** An engineering run's plan, diff, tests, review and promotion state. Refreshed while the run is live; a run that is not an engineering run is never asked. */
export const useEngineering = (runId: string | null | undefined, enabled: boolean, live = false) =>
  useQuery({
    queryKey: ['engineering', runId ?? ''], queryFn: ({ signal }) => api.engineering(runId ?? '', signal),
    enabled: Boolean(runId) && enabled, refetchInterval: live ? POLL_RUN_MS : false, staleTime: 1_000, retry: noRetryOn4xx,
  })

/** The user's promotion decision (approve or reject), and rolling a promotion back. Both refresh the engineering view, the run and the project's rooms. */
export function useEngineeringDecision(runId: string) {
  const client = useQueryClient()
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ['engineering', runId] })
    void client.invalidateQueries({ queryKey: keys.run(runId) })
    void client.invalidateQueries({ queryKey: ['conversation'] })
  }
  const decide = useMutation({ mutationFn: (body: PromotionBody) => api.decidePromotion(runId, body), onSettled: refresh })
  const rollback = useMutation({ mutationFn: (body: RollbackBody) => api.rollbackPromotion(runId, body), onSettled: refresh })
  return { decide, rollback }
}

export function usePostMessage(projectId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: PostMessageBody) => api.postMessage(projectId, body),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ['conversation', projectId] })
      void client.invalidateQueries({ queryKey: keys.project(projectId) })
      void client.invalidateQueries({ queryKey: keys.projects })
    },
  })
}

export const useProject = (id: string | undefined) =>
  useQuery({ queryKey: keys.project(id ?? ''), queryFn: ({ signal }) => api.project(id as string, signal), enabled: Boolean(id), staleTime: 2_000, retry: noRetryOn4xx })

/** Reading a folder (nothing is written) and accepting what was previewed. A mutation each: both are deliberate user actions. */
export const usePreviewImport = () => useMutation({ mutationFn: (body: ImportPreviewBody) => api.previewImport(body) })

export function useImportProject() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: ImportBody) => api.importProject(body),
    onSuccess: (result) => {
      void client.invalidateQueries({ queryKey: keys.projects })
      void client.invalidateQueries({ queryKey: keys.project(result.project_id) })
      void client.invalidateQueries({ queryKey: keys.snapshots(result.project_id) })
    },
  })
}

export const useSnapshots = (projectId: string | undefined) =>
  useQuery({ queryKey: keys.snapshots(projectId ?? ''), queryFn: ({ signal }) => api.snapshots(projectId as string, signal), enabled: Boolean(projectId), staleTime: 5_000, retry: noRetryOn4xx })

export const useSnapshot = (projectId: string | undefined, snapshotId: string | null | undefined) =>
  useQuery({
    queryKey: keys.snapshot(projectId ?? '', snapshotId ?? ''), queryFn: ({ signal }) => api.snapshot(projectId as string, snapshotId as string, signal),
    enabled: Boolean(projectId && snapshotId), staleTime: 5_000, retry: noRetryOn4xx,
  })

export const useVerification = () =>
  useQuery({ queryKey: keys.verification, queryFn: ({ signal }) => api.verification(signal), staleTime: 5_000, retry: noRetryOn4xx })

export function useSetVerification() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (value: VerificationMode) => api.setVerification(value),
    onSuccess: (data) => {
      client.setQueryData(keys.verification, data)
      void client.invalidateQueries({ queryKey: ['agents'] })
    },
  })
}

export const useModels = (enabled = true) =>
  useQuery({ queryKey: keys.models, queryFn: ({ signal }) => api.models(signal), enabled, staleTime: 10_000, retry: false })

export const useOllamaStatus = (enabled = true) =>
  useQuery({ queryKey: keys.ollama, queryFn: ({ signal }) => api.ollamaStatus(signal), enabled, staleTime: 15_000, retry: false })

/** The saved plans. Refreshes slowly, and quickly while any listed run is still being worked on. */
export const useHistory = () =>
  useQuery({
    queryKey: keys.history,
    queryFn: ({ signal }) => api.history(signal),
    refetchInterval: (query) =>
      query.state.data?.entries.some((entry) => entry.run_status === 'running') ? POLL_RUN_MS : POLL_IDLE_MS,
    retry: noRetryOn4xx,
  })

export const useHistoryEntry = (entryId: string | null) =>
  useQuery({
    queryKey: keys.historyEntry(entryId ?? ''),
    queryFn: ({ signal }) => api.historyEntry(entryId ?? '', signal),
    enabled: Boolean(entryId),
    retry: noRetryOn4xx,
  })

/** A run is live while a job holds it or its status is `running`. */
export const runIsLive = (run: Run | undefined): boolean =>
  Boolean(run) && (run?.active_job?.state === 'running' || (run?.status === 'running' && !run.stale))

export const useRun = (runId: string | null | undefined) =>
  useQuery({
    queryKey: keys.run(runId ?? ''),
    queryFn: ({ signal }) => api.run(runId ?? '', signal),
    enabled: Boolean(runId),
    // Also check slowly while an approval is recorded but no job holds the run (the instant before the job registers, or a crashed run): stopping then would freeze the view.
    refetchInterval: (query) => (runIsLive(query.state.data) ? POLL_RUN_MS : query.state.data?.approval_pending_resume === true ? POLL_IDLE_MS : false),
    retry: noRetryOn4xx,
  })

export const useCheckpoint = (runId: string | null | undefined, override: string | null = null, enabled = true) =>
  useQuery({
    queryKey: keys.checkpoint(runId ?? '', override),
    queryFn: ({ signal }) => api.checkpoint(runId ?? '', override, signal),
    enabled: Boolean(runId) && enabled,
    placeholderData: keepPreviousData,
    retry: noRetryOn4xx,
  })

export const useFiles = (runId: string | null | undefined) =>
  useQuery({
    queryKey: keys.files(runId ?? ''),
    queryFn: ({ signal }) => api.files(runId ?? '', signal),
    enabled: Boolean(runId),
    retry: noRetryOn4xx,
  })

export const useFileContent = (runId: string | null | undefined, path: string | null | undefined) =>
  useQuery({
    queryKey: keys.file(runId ?? '', path ?? ''),
    queryFn: ({ signal }) => api.fileContent(runId ?? '', path ?? '', signal),
    enabled: Boolean(runId) && Boolean(path),
    retry: noRetryOn4xx,
  })

/** Poll a job until it ends (succeeded, failed or interrupted); then stop. */
const jobQuery = (jobId: string) => ({
  queryKey: keys.job(jobId),
  queryFn: ({ signal }: { signal: AbortSignal }) => api.job(jobId, signal),
  refetchInterval: (query: { state: { data: Job | undefined } }) => {
    const job = query.state.data
    return job && isTerminal(job.state) ? false : POLL_FAST_MS
  },
  retry: noRetryOn4xx,
})

export const useJob = (jobId: string | null | undefined) =>
  useQuery({ ...jobQuery(jobId ?? ''), enabled: Boolean(jobId) })

export const useJobs = (jobIds: string[]) => useQueries({ queries: jobIds.map(jobQuery) })

export function useCreateRun() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: CreateRunBody) => api.createRun(body),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.history }),
  })
}

export function useApprove(runId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: ApproveBody) => api.approve(runId, body),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.run(runId) })
      void client.invalidateQueries({ queryKey: ['checkpoint', runId] })
      void client.invalidateQueries({ queryKey: keys.history })
    },
  })
}

/** Stop the operation running on a run. The server cuts a model call off at the connection and applies, tests and promotes nothing after it. */
export function useCancelRun(runId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.cancelRun(runId),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.run(runId) })
      void client.invalidateQueries({ queryKey: ['engineering', runId] })
      void client.invalidateQueries({ queryKey: keys.history })
    },
  })
}

export function useReject(runId: string) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: (body: RejectBody) => api.reject(runId, body),
    onSettled: () => {
      void client.invalidateQueries({ queryKey: keys.run(runId) })
      void client.invalidateQueries({ queryKey: ['checkpoint', runId] })
      void client.invalidateQueries({ queryKey: keys.history })
    },
  })
}

export function useClearHistory() {
  const client = useQueryClient()
  return useMutation({
    mutationFn: () => api.clearHistory(),
    onSuccess: () => client.invalidateQueries({ queryKey: keys.history }),
  })
}

/** A short, user-facing message for any error. */
export function describeError(error: unknown): string {
  if (error instanceof ApiError) return error.message
  if (error instanceof Error) return error.message
  return 'Something went wrong.'
}

/** The run's communication trace (read from the run's own messages). Polled while the run is live, like the run itself. */
export const useSnapshotContext = (runId: string | null | undefined, enabled = true) =>
  useQuery({
    queryKey: ['snapshot-context', runId ?? ''], queryFn: ({ signal }) => api.snapshotContext(runId ?? '', signal),
    enabled: Boolean(runId) && enabled, staleTime: 30_000, retry: noRetryOn4xx,
  })

export const useRunTrace = (runId: string | null | undefined, live: boolean, enabled = true) =>
  useQuery({
    queryKey: keys.trace(runId ?? ''),
    queryFn: ({ signal }) => api.trace(runId ?? '', signal),
    enabled: Boolean(runId) && enabled,
    refetchInterval: live ? POLL_RUN_MS : false,
    retry: noRetryOn4xx,
  })
