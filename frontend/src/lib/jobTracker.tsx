import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react'

/**
 * The API has no "list jobs" endpoint, so this browser remembers the jobs IT started (in sessionStorage) and the app
 * polls them by id. The Dashboard labels them honestly as "started in this session".
 */
export interface TrackedJob {
  jobId: string
  kind: 'plan' | 'approve'
  runId: string | null
  label: string
  startedAt: number
}

const STORAGE_KEY = 'aether.trackedJobs'
const MAX_TRACKED = 12

function load(): TrackedJob[] {
  try {
    const raw = sessionStorage.getItem(STORAGE_KEY)
    return raw ? (JSON.parse(raw) as TrackedJob[]) : []
  } catch {
    return []
  }
}

function save(jobs: TrackedJob[]): void {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(jobs))
  } catch {
    /* storage unavailable: the list just lives in memory */
  }
}

interface TrackerValue {
  jobs: TrackedJob[]
  track: (job: Omit<TrackedJob, 'startedAt'>) => void
  attachRun: (jobId: string, runId: string) => void
}

const TrackerContext = createContext<TrackerValue | null>(null)

export function JobTrackerProvider({ children }: { children: ReactNode }) {
  const [jobs, setJobs] = useState<TrackedJob[]>(load)

  const update = useCallback((change: (current: TrackedJob[]) => TrackedJob[]) => {
    setJobs((current) => {
      const next = change(current)
      save(next)
      return next
    })
  }, [])

  const value = useMemo<TrackerValue>(
    () => ({
      jobs,
      track: (job) =>
        update((current) =>
          [{ ...job, startedAt: Date.now() }, ...current.filter((item) => item.jobId !== job.jobId)].slice(0, MAX_TRACKED)),
      attachRun: (jobId, runId) =>
        update((current) => current.map((item) => (item.jobId === jobId && !item.runId ? { ...item, runId } : item))),
    }),
    [jobs, update],
  )

  return <TrackerContext.Provider value={value}>{children}</TrackerContext.Provider>
}

export function useJobTracker(): TrackerValue {
  const value = useContext(TrackerContext)
  if (!value) throw new Error('useJobTracker needs a JobTrackerProvider')
  return value
}
