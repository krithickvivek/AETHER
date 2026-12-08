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

export function Flow({ run }: { run: Run }) {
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
      <div className="orch-top">
        <Panel title="1 · Your requirement" className="orch-brief">
          <p className="brief-text">{truncate(run.requirement, 600)}</p>
          <dl className="kv brief-meta">
            <dt>Run</dt><dd className="mono">{run.run_id}</dd>
            {run.project_type ? <><dt>Project type</dt><dd>{run.project_type}</dd></> : null}
            {run.plan ? <><dt>Plan</dt><dd>{run.plan.steps.length} steps</dd></> : null}
          </dl>
        </Panel>
        <Panel title="2 · Coordination" className="orch-status">
          <div className="stack" style={{ gap: 14 }}>
            <div className="spread">
              <StatusChip status={run.status} variant="icon" />
              {live ? <span className="status status-icon tone-active"><Radio className="status-glyph" size={15} strokeWidth={1.9} aria-hidden="true" /><span className="status-label">Live</span></span> : null}
            </div>
            <ProgressStrip steps={run.progress} />
          </div>
        </Panel>
      </div>

      <Panel title="Agent workflow" flush><Flow run={run} /></Panel>

      {jobId ? <Panel title="Active job"><JobPanel jobId={jobId} /></Panel> : null}

      <Panel title="Agent activity" flush actions={<span className="faint">{(run.events ?? []).length} events</span>}>
        <EventTimeline events={run.events} />
      </Panel>

      <Panel title="3 · Outputs and next steps">
        <div className="row">
          <Link className="btn btn-sm" to={`/planning/${run.run_id}`}>Plan</Link>
          {run.status === 'awaiting_approval' ? <Link className="btn btn-sm btn-primary" to={`/approvals/${run.run_id}`}>Decide</Link> : null}
          <Link className="btn btn-sm" to={`/execution/${run.run_id}`}>Execution</Link>
          {run.files.length ? <Link className="btn btn-sm" to={`/files/${run.run_id}`}>Files ({run.files.length})</Link> : null}
        </div>
      </Panel>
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
        subtitle="Follow one run from your requirement, through the Manager, Planner and your approval, to the files the Developer writes. Every status here is what the backend recorded."
        actions={withRun.length > 0 ? <RunPicker entries={withRun} value={runId ?? null} onChange={(id) => navigate(`/orchestrator/${id}`)} /> : undefined}
      />
      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} /> : null}
      {query.isPending ? <Panel><LoadingBlock rows={5} /></Panel>
      : !runId ? (
        <Panel><EmptyState title="Your next engineering project starts here." icon={<Bot size={26} />} action={<Link className="btn btn-primary btn-sm" to="/planning">Start a New Project</Link>}>Once a plan exists, its agents and their activity are shown here.</EmptyState></Panel>
      ) : run.isPending ? <Panel><LoadingBlock rows={6} /></Panel>
      : run.isError ? <ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="Could not load this run." />
      : <Detail key={runId} run={run.data} />}
    </div>
  )
}
