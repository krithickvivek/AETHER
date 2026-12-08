import { ArrowRight, CheckCheck, FolderTree, PencilRuler } from 'lucide-react'
import { Link, useNavigate } from 'react-router-dom'
import { useJobs, useRun } from '../../api/hooks'
import { useRunGroups } from '../../app/derived'
import { Flow } from '../orchestrator/OrchestratorPage'
import { WaveMesh } from '../../components/brand/WaveMesh'
import { Button } from '../../components/ui/Button'
import { Panel } from '../../components/ui/Page'
import { EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip, ToneStatus } from '../../components/ui/Status'
import { plural, truncate } from '../../lib/format'
import { useJobTracker } from '../../lib/jobTracker'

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
  const { query, entries, pending, running, withFiles } = useRunGroups()
  const { jobs: tracked } = useJobTracker()
  const jobQueries = useJobs(tracked.map((job) => job.jobId))
  const activeJobs = tracked
    .map((job, index) => ({ job, data: jobQueries[index]?.data }))
    .filter((item) => item.data?.state === 'running')
  const latestWithFiles = withFiles[0]
  const focus = running[0] ?? pending[0] ?? entries.find((entry) => entry.run_id) ?? null
  const busy = activeJobs.length > 0 || running.length > 0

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

      <CurrentWorkflow runId={focus?.run_id ?? null} />

      <div className="actions-row">
        <Link to="/planning" className="action-link"><PencilRuler size={18} /><span>Start a new project<small>Describe it and let the agents plan</small></span></Link>
        <Link to="/approvals" className="action-link"><CheckCheck size={18} /><span>Review approvals<small>{pending.length ? plural(pending.length, 'plan') + ' waiting' : 'Nothing waiting'}</small></span></Link>
        <Link to={latestWithFiles?.run_id ? `/files/${latestWithFiles.run_id}` : '/files'} className="action-link"><FolderTree size={18} /><span>Browse generated files<small>{latestWithFiles ? truncate(latestWithFiles.requirement, 34) : 'No projects built yet'}</small></span></Link>
      </div>

    </div>
  )
}
