import { ArrowRight, CheckCheck, FolderTree, PencilRuler } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useConfig, useHealth, useJobs, useModels, useOllamaStatus, useRun } from '../../api/hooks'
import { useRunGroups } from '../../app/derived'
import { agentState, approvalState, Flow } from '../orchestrator/OrchestratorPage'
import { WaveMesh } from '../../components/brand/WaveMesh'
import { Button } from '../../components/ui/Button'
import { Panel } from '../../components/ui/Page'
import { EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip, ToneStatus } from '../../components/ui/Status'
import { formatRelative, plural, truncate } from '../../lib/format'
import { useJobTracker } from '../../lib/jobTracker'

function SystemStatus() {
  const health = useHealth()
  const config = useConfig()
  const wantsOllama = config.data?.default_planner === 'ollama'
  const ollama = useOllamaStatus(wantsOllama)
  const models = useModels()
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
    ...(models.data
      ? [{ name: 'Code model', status: models.data.code_ready ? 'done' : 'waiting', text: models.data.code_ready ? 'Ready' : models.data.code_message ?? 'Not ready' }]
      : []),
  ]
  return (
    <Panel title="System status" flush>
      {rows.map((row) => (
        <div className="health-row" key={row.name}>
          <StatusChip status={row.status} label={row.name} variant="text" />
          <span className="health-text">{row.text}</span>
        </div>
      ))}
    </Panel>
  )
}

const ROLES = [
  { name: 'Manager', does: 'Understands the requirement and sets the checkpoints' },
  { name: 'Planner', does: 'Turns the requirement into a development plan' },
  { name: 'Approval', does: 'Holds the work until you decide' },
  { name: 'Developer', does: 'Writes the project files from the approved plan' },
]

/** The agent team and what each one did on the run that matters most right now (the one running, else one waiting, else the latest). */
function Agents({ runId }: { runId: string | null }) {
  const run = useRun(runId)
  const events = run.data?.events ?? []
  const state = (name: string) => {
    if (!run.data) return { tone: 'idle' as const, status: 'No run yet', detail: '' }
    if (name === 'Approval') return approvalState(run.data)
    return agentState(events, name)
  }
  return (
    <Panel title="Agent team" flush actions={runId ? <Link to={`/orchestrator/${runId}`} className="muted">Open run</Link> : undefined}>
      <div className="agents">
        {ROLES.map(({ name, does }) => {
          const current = state(name)
          return (
            <div className="agent-row" key={name}>
              <span className="agent-name">{name}<small>{does}</small></span>
              <ToneStatus tone={current.tone} label={current.status} />
            </div>
          )
        })}
      </div>
    </Panel>
  )
}

/** The real workflow of the run in focus: the same four stages the Orchestrator shows, from the same backend data. */
function CurrentWorkflow({ runId }: { runId: string | null }) {
  const run = useRun(runId)
  return (
    <Panel title="Current workflow" flush actions={runId ? <Link to={`/orchestrator/${runId}`} className="muted">Open in Orchestrator</Link> : undefined}>
      {!runId ? (
        <EmptyState title="Your next engineering project starts here." action={<Link className="btn btn-primary btn-sm" to="/planning">Start a New Project</Link>}>
          Describe what you want built and the agents will plan it for your approval.
        </EmptyState>
      ) : run.isPending ? <LoadingBlock rows={3} label="Loading workflow" /> : run.data ? (
        <>
          <div className="workflow-title"><StatusChip status={run.data.status} /><strong>{truncate(run.data.requirement, 110)}</strong></div>
          <Flow run={run.data} />
        </>
      ) : <EmptyState title="This run could not be loaded.">Open it from History to try again.</EmptyState>}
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
  const focus = running[0] ?? pending[0] ?? entries.find((entry) => entry.run_id) ?? null
  const busy = activeJobs.length > 0 || running.length > 0

  const total = entries.length
  const figure = (value: number) => (query.isPending ? '–' : value)

  return (
    <div className="stack" style={{ gap: 24 }}>
      <section className="hero" aria-labelledby="hero-title">
        <WaveMesh />
        <div className="hero-copy">
          <h1 id="hero-title">Your engineering workspace</h1>
          <p>Track your projects, review agent decisions, and see how AETHER is building.</p>
          <div className="hero-actions">
            <Button variant="primary" icon={<ArrowRight size={16} />} onClick={() => navigate('/planning')}>Start a New Project</Button>
            <Link to="/history" className="btn btn-on-brand">View Recent Runs</Link>
          </div>
        </div>
      </section>

      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} title="Could not load your runs." /> : null}

      <div className={`now ${busy ? 'tone-active' : pending.length > 0 ? 'tone-wait' : 'tone-idle'}`} role="status" aria-label="Current activity">
        {query.isPending ? <span className="faint">Checking activity…</span> : busy ? (
          <>
            <div className="now-text">
              <ToneStatus tone="active" label="Working" />
              <span><strong>{activeJobs[0]?.job.label ?? (running[0] ? truncate(running[0].requirement, 80) : 'A job is running')}</strong><div className="now-sub">The agents are building. You can leave this page; progress is saved.</div></span>
            </div>
            <Link to={running[0]?.run_id ? `/execution/${running[0].run_id}` : '/execution'} className="btn btn-sm">Watch progress</Link>
          </>
        ) : pending.length > 0 ? (
          <>
            <div className="now-text">
              <ToneStatus tone="wait" label="Needs you" />
              <span><strong>{plural(pending.length, 'plan')} waiting for your decision</strong><div className="now-sub">Nothing is built until you approve.</div></span>
            </div>
            <Link to="/approvals" className="btn btn-sm btn-primary">Review and decide</Link>
          </>
        ) : (
          <div className="now-text">
            <ToneStatus tone="idle" label="Idle" />
            <span><strong>Nothing is running and nothing is waiting.</strong><div className="now-sub">Start a new project to begin a plan.</div></span>
          </div>
        )}
      </div>

      <div className="strip" role="group" aria-label="Run summary">
        <div className="strip-item"><span className="label">Total runs</span><span className="strip-value">{figure(total)}</span></div>
        <div className="strip-item"><span className="label">In progress</span><span className="strip-value" style={{ color: running.length ? 'var(--status-running-text)' : undefined }}>{figure(running.length)}</span></div>
        <div className="strip-item"><span className="label">Completed</span><span className="strip-value">{figure(completed.length)}</span></div>
        <div className="strip-item"><span className="label">Awaiting approval</span><span className="strip-value" style={{ color: pending.length ? 'var(--status-warning-text)' : undefined }}>{figure(pending.length)}</span></div>
        <div className="strip-item"><span className="label">Needs attention</span><span className="strip-value" style={{ color: failed.length ? 'var(--status-error-text)' : undefined }}>{figure(failed.length)}</span></div>
      </div>

      <CurrentWorkflow runId={focus?.run_id ?? null} />

      <div className="actions-row">
        <Link to="/planning" className="action-link"><PencilRuler size={18} /><span>Start a new project<small>Describe it and let the agents plan</small></span></Link>
        <Link to="/approvals" className="action-link"><CheckCheck size={18} /><span>Review approvals<small>{pending.length ? plural(pending.length, 'plan') + ' waiting' : 'Nothing waiting'}</small></span></Link>
        <Link to={latestWithFiles?.run_id ? `/files/${latestWithFiles.run_id}` : '/files'} className="action-link"><FolderTree size={18} /><span>Browse generated files<small>{latestWithFiles ? truncate(latestWithFiles.requirement, 34) : 'No projects built yet'}</small></span></Link>
      </div>

      <div className="console">
        <Panel title="Recent runs" flush actions={<Link to="/history" className="muted">All history</Link>}>
          {query.isPending ? <LoadingBlock rows={4} /> : entries.length === 0 ? (
            <EmptyState title="No runs yet" action={<Button variant="primary" size="sm" onClick={() => navigate('/planning')}>Start a New Project</Button>}>
              Every plan you create is saved here, newest first.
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
          <Agents runId={focus?.run_id ?? null} />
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
            <div className="faint" style={{ padding: '10px 0 14px', fontSize: 12 }}>
              Jobs are listed for this browser session only: the API has no list of all jobs.
            </div>
          </Panel>
        </div>
      </div>
    </div>
  )
}
