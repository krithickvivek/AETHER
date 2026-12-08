import { Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useClearHistory, useHistory, useHistoryEntry } from '../../api/hooks'
import type { HistoryEntry } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { Dialog } from '../../components/ui/Dialog'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ProgressStrip, StatusChip } from '../../components/ui/Status'
import { formatDateTime, labelOf, plural, truncate } from '../../lib/format'
import { useNotice } from '../../lib/notices'
import { Features, PlanPanel } from '../shared/PlanPanel'

const CONFIRM_WORD = 'DELETE'

function ClearDialog({ open, count, onClose }: { open: boolean; count: number; onClose: () => void }) {
  const clear = useClearHistory()
  const notice = useNotice()
  const [typed, setTyped] = useState('')
  const ready = typed.trim() === CONFIRM_WORD

  function confirm() {
    clear.mutate(undefined, {
      onSuccess: () => { notice('success', 'History cleared. Runs and generated projects were not touched.'); setTyped(''); onClose() },
      onError: (error) => notice('error', error instanceof Error ? error.message : 'History could not be cleared.'),
    })
  }

  return (
    <Dialog open={open} title="Clear all history?" onClose={() => { setTyped(''); onClose() }}
      footer={<><Button variant="ghost" onClick={() => { setTyped(''); onClose() }}>Cancel</Button><Button variant="danger-solid" disabled={!ready} loading={clear.isPending} onClick={confirm}>Clear history</Button></>}>
      <p className="muted">This removes the list of {plural(count, 'saved plan')} from AETHER's history. It cannot be undone.</p>
      <Banner tone="info">Runs and generated project files are <strong>not</strong> deleted: only the history list is emptied.</Banner>
      <div className="field">
        <label className="field-label" htmlFor="confirm-clear">Type {CONFIRM_WORD} to confirm</label>
        <input id="confirm-clear" className="input" autoComplete="off" value={typed} onChange={(event) => setTyped(event.target.value)} />
      </div>
    </Dialog>
  )
}

function EntryDetail({ entry }: { entry: HistoryEntry }) {
  const detail = useHistoryEntry(entry.entry_id)
  return (
    <div className="stack">
      <Panel>
        <div className="stack" style={{ gap: 10 }}>
          <div className="spread"><h2 style={{ fontSize: 16 }}>{truncate(entry.requirement, 160)}</h2><StatusChip status={entry.run_status} variant="text" /></div>
          <div className="row faint"><span>{formatDateTime(entry.started_at)}</span><span>{entry.planner_name || 'no planner'}</span><span>{plural(entry.step_count, 'step')}</span>{entry.file_count ? <span>{plural(entry.file_count, 'file')}</span> : null}</div>
          <div className="row">
            {entry.run_id ? (
              <>
                <Link className="btn btn-sm" to={`/orchestrator/${entry.run_id}`}>Orchestrator</Link>
                {entry.run_status === 'awaiting_approval' ? <Link className="btn btn-sm btn-primary" to={`/approvals/${entry.run_id}`}>Decide</Link> : null}
                {entry.file_count ? <Link className="btn btn-sm" to={`/files/${entry.run_id}`}>Files</Link> : null}
              </>
            ) : <span className="faint">This plan has no stored run to open.</span>}
          </div>
        </div>
      </Panel>
      {entry.context_state !== 'ok' ? <Banner tone="warn" title="The stored run is not available.">{entry.context_state === 'missing' ? 'Its folder is missing.' : 'It could not be read.'} Only the saved plan is shown.</Banner> : null}
      {detail.isPending ? <Panel><LoadingBlock rows={5} /></Panel> : detail.isError ? <ErrorBanner error={detail.error} onRetry={() => void detail.refetch()} /> : (
        <>
          <Panel title="Saved plan" flush>
            <div style={{ padding: '14px 20px', margin: '0 -20px', borderBottom: '1px solid var(--line-strong)' }}><Features run={detail.data} /></div>
            <PlanPanel run={detail.data} />
          </Panel>
          {detail.data.progress.length > 0 ? <Panel title="Progress"><ProgressStrip steps={detail.data.progress} /></Panel> : null}
        </>
      )}
    </div>
  )
}

export function HistoryPage() {
  const history = useHistory()
  const [search, setSearch] = useSearchParams()
  const [filter, setFilter] = useState('all')
  const [clearing, setClearing] = useState(false)
  const entries = history.data?.entries ?? []
  const shown = entries.filter((entry) => filter === 'all' || entry.run_status === filter)
  const selected = entries.find((entry) => entry.entry_id === search.get('entry')) ?? null
  const statuses = Array.from(new Set(entries.map((entry) => entry.run_status).filter((s): s is string => Boolean(s))))

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="History" subtitle="Plans AETHER has saved, newest first. Only the newest few are kept."
        actions={<Button variant="danger" icon={<Trash2 size={14} />} disabled={entries.length === 0} onClick={() => setClearing(true)}>Clear history</Button>} />

      {history.isError ? <ErrorBanner error={history.error} onRetry={() => void history.refetch()} title="Could not load the history." /> : null}
      {history.data && history.data.file_state !== 'ok' && history.data.file_state !== 'missing' ? (
        <Banner tone="error" title={`The history file is ${history.data.file_state}.`}>It was left untouched. {history.data.problems.join(' ')}</Banner>
      ) : null}
      {history.data && history.data.problems.length > 0 && history.data.file_state === 'ok' ? <Banner tone="warn" title="Some saved entries were skipped.">{history.data.problems.join(' ')}</Banner> : null}

      {history.isPending ? <Panel><LoadingBlock rows={6} /></Panel> : entries.length === 0 && history.data ? (
        <Panel><EmptyState title="The history is empty" action={<Link className="btn btn-primary btn-sm" to="/planning">Create a plan</Link>}>Plans you create are saved here.</EmptyState></Panel>
      ) : (
        <div className={selected ? 'grid-split is-halves' : undefined}>
          <Panel title={`${plural(shown.length, 'plan')}${filter !== 'all' ? ` · ${labelOf(filter)}` : ''}`} flush
            actions={statuses.length > 1 ? (
              <select className="select" aria-label="Filter by status" style={{ width: 'auto', padding: '4px 30px 4px 10px' }} value={filter} onChange={(event) => setFilter(event.target.value)}>
                <option value="all">All statuses</option>
                {statuses.map((status) => <option key={status} value={status}>{labelOf(status)}</option>)}
              </select>
            ) : undefined}>
            <div className="table-scroll">
              <table className="table table-stack">
                <thead><tr><th>Requirement</th><th>Status</th><th>When</th><th className="num">Files</th></tr></thead>
                <tbody>
                  {shown.map((entry) => (
                    <tr key={entry.entry_id} className={`is-clickable${selected?.entry_id === entry.entry_id ? ' is-selected' : ''}`} onClick={() => setSearch({ entry: entry.entry_id })}
                      onKeyDown={(event) => { if (event.key === 'Enter') setSearch({ entry: entry.entry_id }) }} tabIndex={0} aria-selected={selected?.entry_id === entry.entry_id}>
                      <td className="cell-title">{truncate(entry.requirement, 70)}</td>
                      <td data-label="Status"><StatusChip status={entry.run_status} variant="text" /></td>
                      <td className="muted nowrap" data-label="When">{formatDateTime(entry.started_at)}</td>
                      <td className="num muted" data-label="Files">{entry.file_count ?? '–'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
          {selected ? <EntryDetail key={selected.entry_id} entry={selected} /> : null}
        </div>
      )}
      {!selected && entries.length > 0 ? <p className="faint">Select a plan to see its saved details.</p> : null}

      <ClearDialog open={clearing} count={entries.length} onClose={() => setClearing(false)} />
    </div>
  )
}
