import { useMemo } from 'react'
import { useHistory } from '../api/hooks'
import type { HistoryEntry } from '../api/types'

/**
 * Lists derived from the saved-plan history (the API's only list of runs). A run that was never saved to history
 * (for example when saving the history failed) is not listed here; it can still be opened by its address.
 */
export function useRunGroups() {
  const history = useHistory()
  const entries = useMemo<HistoryEntry[]>(() => history.data?.entries ?? [], [history.data])
  return useMemo(() => {
    const withRun = entries.filter((entry) => entry.run_id)
    return {
      query: history,
      entries,
      pending: withRun.filter((entry) => entry.run_status === 'awaiting_approval'),
      running: withRun.filter((entry) => entry.run_status === 'running'),
      completed: withRun.filter((entry) => entry.run_status === 'completed'),
      failed: withRun.filter((entry) => entry.run_status === 'failed'),
      withFiles: withRun.filter((entry) => (entry.file_count ?? 0) > 0),
      executable: withRun.filter((entry) => ['running', 'completed', 'failed'].includes(entry.run_status ?? '')),
    }
  }, [entries, history])
}
