import { Bot, CheckCheck, Code2, Compass, PencilRuler, Radio } from 'lucide-react'
import { useEffect, type ReactNode } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { runIsLive, useRun } from '../../api/hooks'
import type { EventView, Run } from '../../api/types'
import { useRunGroups } from '../../app/derived'
import { PageHead, Panel } from '../../components/ui/Page'
import { EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ProgressStrip, StatusChip } from '../../components/ui/Status'
import { labelOf, toneOf, truncate, type Tone } from '../../lib/format'
import { EventTimeline } from '../shared/EventTimeline'
import { JobPanel } from '../shared/JobPanel'
import { RunPicker } from '../shared/RunPicker'

interface NodeState { tone: Tone; status: string; detail: string }

/** An agent's state is its latest recorded event. An agent with no events has simply not been reached. */
export function agentState(events: EventView[], agent: string): NodeState {
  const own = events.filter((event) => event.agent === agent)
  const last = own[own.length - 1]
  if (!last) return { tone: 'idle', status: 'Not reached', detail: 'No activity recorded' }
  return { tone: toneOf(last.status), status: labelOf(last.status), detail: last.action }
}

/** The Approval node comes from the API's own progress strip, never from guessing. */
export function approvalState(run: Run): NodeState {
  const step = run.progress.find((item) => item.title === 'Approval')
  if (!step) return { tone: 'idle', status: 'Not reached', detail: '' }
  return { tone: toneOf(step.status), status: step.status === 'current' ? 'Waiting for you' : labelOf(step.status), detail: step.detail }
}

function Node({ icon, name, state, linkTone }: { icon: ReactNode; name: string; state: NodeState; linkTone?: Tone }) {
  return (
    <div className={`flow-node tone-${state.tone}${linkTone === 'done' ? ' link-done' : linkTone === 'active' ? ' link-active' : ''}`}>
      <span className="flow-icon" aria-hidden="true">{icon}</span>
      <span className="flow-name">{name}</span>
      <span className="flow-status">{state.status}</span>
      {state.detail !== state.status ? <span className="flow-detail">{state.detail}</span> : null}
    </div>
  )
}

function Flow({ run }: { run: Run }) {
  const events = run.events ?? []
  const manager = agentState(events, 'Manager')
  const planner = agentState(events, 'Planner')
  const approval = approvalState(run)
  const developer = agentState(events, 'Developer')
  const link = (from: NodeState): Tone | undefined => (from.tone === 'done' ? 'done' : from.tone === 'active' ? 'active' : undefined)
  return (
    <div className="flow" role="group" aria-label="Agent workflow: Manager, Planner, Approval, Developer">
      <Node icon={<Compass size={18} />} name="Manager" state={manager} linkTone={link(manager)} />
      <Node icon={<PencilRuler size={18} />} name="Planner" state={planner} linkTone={link(planner)} />
      <Node icon={<CheckCheck size={18} />} name="Approval" state={approval} linkTone={link(approval)} />
      <Node icon={<Code2 size={18} />} name="Developer" state={developer} />
    </div>
  )
}

function Detail({ run }: { run: Run }) {
  const live = runIsLive(run)
  const jobId = run.active_job?.job_id
  return (
    <div className="stack">
      <Panel>
        <div className="stack" style={{ gap: 12 }}>
          <div className="spread">
            <div className="row" style={{ minWidth: 0 }}>
              <StatusChip status={run.status} variant="icon" />
              <strong style={{ overflow: 'hidden', textOverflow: 'ellipsis' }}>{truncate(run.requirement, 120)}</strong>
            </div>
            {live ? <span className="status status-icon tone-active"><Radio className="status-glyph" size={15} strokeWidth={1.9} aria-hidden="true" /><span className="status-label">Live</span></span> : null}
          </div>
          <ProgressStrip steps={run.progress} />
        </div>
      </Panel>

      <Panel title="Workflow" flush><Flow run={run} /></Panel>

      {jobId ? <Panel title="Active job"><JobPanel jobId={jobId} /></Panel> : null}

      <Panel title="Activity" flush actions={<span className="faint">{(run.events ?? []).length} events</span>}>
        <EventTimeline events={run.events} />
      </Panel>

      <div className="row">
        <Link className="btn btn-sm" to={`/planning/${run.run_id}`}>Plan</Link>
        {run.status === 'awaiting_approval' ? <Link className="btn btn-sm btn-primary" to={`/approvals/${run.run_id}`}>Decide</Link> : null}
        <Link className="btn btn-sm" to={`/execution/${run.run_id}`}>Execution</Link>
        {run.files.length ? <Link className="btn btn-sm" to={`/files/${run.run_id}`}>Files</Link> : null}
      </div>
    </div>
  )
}

export function OrchestratorPage() {
  const { runId } = useParams()
  const navigate = useNavigate()
  const { query, entries } = useRunGroups()
  const withRun = entries.filter((entry) => entry.run_id)
  const run = useRun(runId)

  useEffect(() => {
    const first = withRun[0]?.run_id
    if (!runId && first) navigate(`/orchestrator/${first}`, { replace: true })
  }, [runId, withRun, navigate])

  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead
        title="Orchestrator"
        subtitle="Manager → Planner → Approval → Developer. Each stage shows the latest status the backend recorded for it, and the activity below is the run's real event log."
        actions={withRun.length > 0 ? <RunPicker entries={withRun} value={runId ?? null} onChange={(id) => navigate(`/orchestrator/${id}`)} /> : undefined}
      />
      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} /> : null}
      {query.isPending ? <Panel><LoadingBlock rows={5} /></Panel>
      : !runId ? (
        <Panel><EmptyState title="No runs to show" icon={<Bot size={26} />} action={<Link className="btn btn-primary btn-sm" to="/planning">Create a plan</Link>}>Once a plan exists, its agents and their activity are shown here.</EmptyState></Panel>
      ) : run.isPending ? <Panel><LoadingBlock rows={6} /></Panel>
      : run.isError ? <ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="Could not load this run." />
      : <Detail key={runId} run={run.data} />}
    </div>
  )
}
