import { CheckCheck, FolderTree, PencilRuler } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useConfig, useHealth, useJobs, useOllamaStatus } from '../../api/hooks'
import { useRunGroups } from '../../app/derived'
import { Button } from '../../components/ui/Button'
import { PageHead, Panel } from '../../components/ui/Page'
import { EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { formatRelative, plural, truncate } from '../../lib/format'
import { useJobTracker } from '../../lib/jobTracker'

function SystemStatus() {
  const health = useHealth()
  const config = useConfig()
  const wantsOllama = config.data?.default_planner === 'ollama'
  const ollama = useOllamaStatus(wantsOllama)
  const rows = [
    {
      name: 'API',
      status: health.isError ? 'failed' : health.data ? 'done' : 'pending',
      text: health.isError ? 'Not reachable' : health.data ? `${health.data.api_version} · ${health.data.writes_enabled ? 'writes enabled' : 'read-only'}` : 'Checking…',
    },
    {
      name: 'Storage',
      status: config.data ? (config.data.locations.runs_folder_valid ? 'done' : 'failed') : config.isError ? 'failed' : 'pending',
      text: config.data ? (config.data.locations.runs ?? 'Runs folder not usable') : 'Checking…',
    },
    {
      name: 'Default planner',
      status: wantsOllama ? (ollama.data?.ready ? 'done' : 'waiting') : config.data ? 'done' : 'pending',
      text: config.data
        ? wantsOllama
          ? `Local AI (${config.data.model}) · ${ollama.data?.ready ? 'ready' : 'not ready, rule-based fallback'}`
          : 'Rule-based'
        : 'Checking…',
    },
  ]
  return (
    <Panel title="System status" flush>
      <div className="divided">
        {rows.map((row) => (
          <div className="list-row" key={row.name}>
            <div className="row"><StatusChip status={row.status} label={row.name} /><span className="muted" style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{row.text}</span></div>
          </div>
        ))}
      </div>
    </Panel>
  )
}

export function DashboardPage() {
  const navigate = useNavigate()
  const { query, entries, pending, completed, failed, running, withFiles } = useRunGroups()
  const { jobs: tracked } = useJobTracker()
  const jobQueries = useJobs(tracked.map((job) => job.jobId))
  const activeJobs = tracked
    .map((job, index) => ({ job, data: jobQueries[index]?.data }))
    .filter((item) => item.data?.state === 'running')
  const recentJobs = tracked.map((job, index) => ({ job, data: jobQueries[index]?.data })).slice(0, 5)
  const latestWithFiles = withFiles[0]

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead
        title="Dashboard"
        subtitle="What AETHER is doing, what needs your decision, and what it has built."
        actions={<Button variant="primary" icon={<PencilRuler size={15} />} onClick={() => navigate('/planning')}>New plan</Button>}
      />

      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} title="Could not load your runs." /> : null}

      <div className="strip" role="group" aria-label="Run summary">
        <div className="strip-item"><span className="label">Plans saved</span><span className="strip-value">{query.isPending ? '–' : entries.length}</span></div>
        <div className="strip-item"><span className="label">Awaiting approval</span><span className="strip-value" style={{ color: pending.length ? 'var(--wait)' : undefined }}>{query.isPending ? '–' : pending.length}</span></div>
        <div className="strip-item"><span className="label">Completed</span><span className="strip-value">{query.isPending ? '–' : completed.length}</span></div>
        <div className="strip-item"><span className="label">Failed</span><span className="strip-value" style={{ color: failed.length ? 'var(--fail)' : undefined }}>{query.isPending ? '–' : failed.length}</span></div>
      </div>

      <div className="quick">
        <Link to="/planning" className="quick-item"><PencilRuler size={18} /><span>Plan new software<small>Describe it and let the agents plan</small></span></Link>
        <Link to="/approvals" className="quick-item"><CheckCheck size={18} /><span>Review approvals<small>{pending.length ? plural(pending.length, 'plan') + ' waiting' : 'Nothing waiting'}</small></span></Link>
        <Link to={latestWithFiles?.run_id ? `/files/${latestWithFiles.run_id}` : '/files'} className="quick-item"><FolderTree size={18} /><span>Browse generated files<small>{latestWithFiles ? truncate(latestWithFiles.requirement, 34) : 'No projects built yet'}</small></span></Link>
      </div>

      <div className="grid-2">
        <Panel title="Recent runs" flush actions={<Link to="/history" className="muted">All history</Link>}>
          {query.isPending ? <LoadingBlock rows={4} /> : entries.length === 0 ? (
            <EmptyState title="No runs yet" action={<Button variant="primary" size="sm" onClick={() => navigate('/planning')}>Create the first plan</Button>}>
              Plans you create are saved here, newest first.
            </EmptyState>
          ) : (
            <div className="divided">
              {entries.slice(0, 7).map((entry) => (
                <Link key={entry.entry_id} className="list-row" to={entry.run_id ? `/orchestrator/${entry.run_id}` : '/history'}>
                  <span className="list-row-title">{truncate(entry.requirement, 70)}</span>
                  <StatusChip status={entry.run_status} />
                  <span className="list-row-meta">
                    <span>{formatRelative(entry.started_at)}</span>
                    <span>{entry.planner_name || 'no planner'}</span>
                    {entry.file_count ? <span>{plural(entry.file_count, 'file')}</span> : null}
                  </span>
                </Link>
              ))}
            </div>
          )}
        </Panel>

        <div className="stack">
          <SystemStatus />
          <Panel title="Active jobs" flush>
            {recentJobs.length === 0 && running.length === 0 ? (
              <EmptyState title="No jobs started in this session">Jobs you start appear here while they run.</EmptyState>
            ) : (
              <div className="divided">
                {recentJobs.map(({ job, data }) => (
                  <Link key={job.jobId} className="list-row" to={job.kind === 'approve' ? `/execution/${job.runId ?? data?.run_id ?? ''}` : `/planning/${job.runId ?? data?.run_id ?? ''}`}>
                    <span className="list-row-title">{job.label}</span>
                    <StatusChip status={data?.state ?? 'queued'} />
                    <span className="list-row-meta"><span>{job.kind === 'plan' ? 'Planning' : 'Developer'}</span><span>{formatRelative(new Date(job.startedAt).toISOString())}</span></span>
                  </Link>
                ))}
                {running.filter((entry) => !activeJobs.some((item) => item.data?.run_id === entry.run_id)).map((entry) => (
                  <Link key={entry.entry_id} className="list-row" to={`/orchestrator/${entry.run_id}`}>
                    <span className="list-row-title">{truncate(entry.requirement, 60)}</span>
                    <StatusChip status="running" />
                    <span className="list-row-meta"><span>Run in progress (saved history)</span></span>
                  </Link>
                ))}
              </div>
            )}
            <div className="faint" style={{ padding: '8px 20px 14px', fontSize: 12 }}>
              Jobs are listed for this browser session only: the API has no list of all jobs.
            </div>
          </Panel>
        </div>
      </div>
    </div>
  )
}
