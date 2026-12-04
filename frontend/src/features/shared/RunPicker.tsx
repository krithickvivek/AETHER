import type { HistoryEntry } from '../../api/types'
import { labelOf, truncate } from '../../lib/format'

interface Props {
  entries: HistoryEntry[]
  value: string | null
  onChange: (runId: string) => void
  label?: string
}

/** Choose a saved run. Entries come from the history list. */
export function RunPicker({ entries, value, onChange, label = 'Run' }: Props) {
  return (
    <div className="field" style={{ minWidth: 260 }}>
      <label className="field-label" htmlFor="run-picker">{label}</label>
      <select id="run-picker" className="select" value={value ?? ''} onChange={(event) => onChange(event.target.value)}>
        {value && !entries.some((entry) => entry.run_id === value) ? <option value={value}>{value} (not in history)</option> : null}
        {entries.map((entry) => (
          <option key={entry.entry_id} value={entry.run_id ?? ''}>
            {truncate(entry.requirement, 56)} · {labelOf(entry.run_status)}
          </option>
        ))}
      </select>
    </div>
  )
}
