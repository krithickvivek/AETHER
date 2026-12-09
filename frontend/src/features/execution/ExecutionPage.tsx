import { FolderTree } from 'lucide-react'
import { useEffect } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useRun } from '../../api/hooks'
import type { Run } from '../../api/types'
import { useRunGroups } from '../../app/derived'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ProgressStrip, StatusChip } from '../../components/ui/Status'
import { formatBytes, formatRelative, plural, truncate } from '../../lib/format'
import { EventTimeline } from '../shared/EventTimeline'
import { MessageFeed } from '../shared/MessageFeed'
import { ReviewPanel, TestPanel } from '../shared/VerificationPanel'
import { ValidationPanel } from '../shared/ValidationPanel'
import { JobPanel } from '../shared/JobPanel'

function Detail({ run, jobParam }: { run: Run; jobParam: string | null }) {
  const runId = run.run_id ?? ''
  const jobId = run.active_job?.job_id ?? jobParam
  const developerEvents = (run.events ?? []).filter((event) => event.agent === 'Developer')
  const total = run.files.reduce((sum, file) => sum + file.size, 0)

  return (
    <div className="stack">
      <Panel>
        <div className="stack" style={{ gap: 12 }}>
          <div className="spread"><h2 style={{ fontSize: 16 }}>{truncate(run.requirement, 150)}</h2><StatusChip status={run.approval_pending_resume && !run.active_job ? 'awaiting_approval' : run.status} label={run.approval_pending_resume && !run.active_job ? 'Approved, not finished' : undefined} variant="tonal" /></div>
          <ProgressStrip steps={run.progress} />
          <span className="faint mono">run {runId} · started {formatRelative(run.started_at)}</span>
        </div>
      </Panel>

      {run.status === 'completed' ? (
        <Banner tone="ok" title={`The Developer generated ${plural(run.files.length, 'file')}.`}>
          {run.generation?.strategy === 'generated' ? 'Written by the local language model and validated statically. ' : run.template_title ? `Template: ${run.template_title}. ` : ''}{run.tests?.executed ? 'Its own tests were run in an isolated sandbox, never on this computer. ' : 'Generated code has not been run. '}Review it before you use it.
        </Banner>
      ) : null}
      {run.status === 'failed' || run.developer_error ? (
        <Banner tone="error" title="The Developer could not complete this project.">{run.developer_error ?? run.error ?? 'No further detail was recorded.'}</Banner>
      ) : null}
      {run.status === 'cancelled' ? <Banner tone="info" title="This plan was rejected.">No files were generated.</Banner> : null}
      {run.approval_pending_resume && !run.active_job ? (
        <Banner tone="warn" title="Approved, but the Developer did not finish."
          action={<Link className="btn btn-sm" to={`/approvals/${runId}`}>Resume</Link>}>
          The approval is on record. Resuming continues without a second approval.
        </Banner>
      ) : null}
      {run.stale ? <Banner tone="warn" title="This run looks stuck.">It is marked running but nothing has happened for a while, and no job is working on it.</Banner> : null}

      {jobId ? <Panel title="Developer job"><JobPanel jobId={jobId} slowAfterSeconds={run.generation || run.architecture ? 120 : 20} /></Panel> : null}
      {run.generation ? <Panel title="Generation and validation"><ValidationPanel generation={run.generation} /></Panel> : null}
      {run.review ? <Panel title="Code review"><ReviewPanel review={run.review} /></Panel> : null}
      {run.tests ? <Panel title="Tests"><TestPanel report={run.tests} /></Panel> : null}
      {run.documentation ? <Panel title="Engineering report"><pre id="report" className="doc-text">{run.documentation}</pre></Panel> : null}
      {(run.messages ?? []).length > 0 ? <Panel title={`Agent communication (${run.messages.length})`} flush actions={<Link className="btn btn-sm" to={`/orchestrator/${runId}`}>Open in Orchestrator</Link>}><MessageFeed messages={run.messages} /></Panel> : null}

      <Panel title={`Generated files (${run.files.length})`} flush actions={run.files.length ? <Link to={`/files/${runId}`} className="btn btn-sm"><FolderTree size={13} /> Browse files</Link> : undefined}>
        {run.files.length === 0 ? <EmptyState title="No files yet">Files appear here once the Developer has written them.</EmptyState> : (
          <div className="table-scroll">
            <table className="table">
              <thead><tr><th>File</th><th>Plan steps</th><th className="num">Size</th></tr></thead>
              <tbody>
                {run.files.map((file) => (
                  <tr key={file.path}><td className="mono"><Link to={`/files/${runId}?path=${encodeURIComponent(file.path)}`}>{file.path}</Link></td><td className="muted">{file.covers.length ? file.covers.join(', ') : '–'}</td><td className="num muted">{formatBytes(file.size)}</td></tr>
                ))}
              </tbody>
            </table>
            <div className="faint" style={{ padding: '10px 20px', margin: '0 -20px' }}>{formatBytes(total)} in total{run.workspace ? ` · ${run.workspace.display_path}` : ''}</div>
          </div>
        )}
      </Panel>

      <Panel title="Developer activity" flush>
        <EventTimeline events={developerEvents.length ? developerEvents : null} />
      </Panel>
    </div>
  )
}

export function ExecutionPage() {
  const { runId } = useParams()
  const [search] = useSearchParams()
  const navigate = useNavigate()
  const { query, executable } = useRunGroups()
  const run = useRun(runId)

  useEffect(() => {
    const first = executable[0]?.run_id
    if (!runId && first) navigate(`/execution/${first}`, { replace: true })
  }, [runId, executable, navigate])

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Execution" subtitle="The Developer builds the approved project, from a tested template or with the local code model. Progress, validation results and any errors are shown as the API reports them." />
      <div className="grid-split">
        <Panel title="Runs" flush>
          {query.isPending ? <LoadingBlock rows={3} /> : query.isError ? <div style={{ padding: 16 }}><ErrorBanner error={query.error} onRetry={() => void query.refetch()} /></div> : executable.length === 0 ? (
            <EmptyState title="Nothing has been built yet" action={<Link className="btn btn-sm" to="/approvals">Review approvals</Link>}>Approved plans run here.</EmptyState>
          ) : (
            <div className="divided">
              {executable.map((entry) => (
                <Link key={entry.entry_id} to={`/execution/${entry.run_id}`} className={`list-row${entry.run_id === runId ? ' is-selected' : ''}`}>
                  <span className="list-row-title">{truncate(entry.requirement, 52)}</span>
                  <StatusChip status={entry.run_status} />
                  <span className="list-row-meta"><span>{formatRelative(entry.started_at)}</span>{entry.file_count ? <span>{plural(entry.file_count, 'file')}</span> : null}</span>
                </Link>
              ))}
            </div>
          )}
        </Panel>
        <div>
          {!runId ? <Panel><EmptyState title="Select a run">Choose a run on the left.</EmptyState></Panel>
          : run.isPending ? <Panel><LoadingBlock rows={6} /></Panel>
          : run.isError ? <ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="Could not load this run." />
          : <Detail key={runId} run={run.data} jobParam={search.get('job')} />}
        </div>
      </div>
    </div>
  )
}
