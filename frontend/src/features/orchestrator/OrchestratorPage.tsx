import { Bot, Radio } from 'lucide-react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { runIsLive, useAgents, useRun, useRunTrace } from '../../api/hooks'
import type { AgentMessage, Run } from '../../api/types'
import { useRunGroups } from '../../app/derived'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { truncate } from '../../lib/format'
import { AgentGraph } from '../shared/AgentGraph'
import { AgentInspector } from '../shared/AgentInspector'
import { EventTimeline } from '../shared/EventTimeline'
import { JobPanel } from '../shared/JobPanel'
import { DirectExchanges } from '../shared/DirectExchanges'
import { CommunicationWorkspace } from '../shared/CommunicationWorkspace'
import { isDirectMessage } from '../shared/conversations'
import { MessageFeed } from '../shared/MessageFeed'
import { TraceView } from '../shared/TraceView'
import { RunPicker } from '../shared/RunPicker'
import { EngineeringPanel } from '../shared/EngineeringPanel'

const PHASES: Record<string, string> = { awaiting_approval: 'Waiting for your approval', running: 'Agents are working', completed: 'Finished', failed: 'Stopped by a failure', cancelled: 'Plan rejected' }

/** The project as the team sees it, kept short: what was asked, where it stands, who is on it, what is open. */
export function ProjectContextPanel({ run }: { run: Run }) {
  const tasks = run.tasks ?? []
  const states = run.agent_states ?? []
  const messages = run.messages ?? []
  const pending = tasks.filter((task) => task.status === 'pending')
  const failed = tasks.filter((task) => task.status === 'failed')
  const active = states.find((item) => item.state === 'working' && item.name !== 'Manager') ?? states.find((item) => item.state === 'waiting')
  const raised = messages.filter((m) => (m.kind === 'issue' || m.kind === 'clarification_request' || m.kind === 'escalation') && m.status === 'open')
  const issues = new Set<string>(raised.map((m) => m.summary))
  failed.forEach((task) => issues.add(`${task.owner} failed: ${task.title}`))
  if (raised.length === 0) {   // runs saved before agents could raise issues: derive them from the reports
    if (run.review && (run.review.blockers > 0 || run.review.majors > 0)) issues.add(`Review: ${run.review.blockers} blocker and ${run.review.majors} major finding(s) open`)
    if (run.tests && !run.tests.executed) issues.add(`Tests were not run: ${run.tests.reason}`)
  }
  const decision = run.status === 'awaiting_approval' && !run.approval_pending_resume ? 'Checkpoint A is waiting for you' : (run.approvals ?? []).map((a) => `Checkpoint ${a.checkpoint}: ${a.decision}`).join('; ')
  return (
    <dl className="kv" aria-label="Project context details">
      <dt>Request</dt><dd>{truncate(run.requirement, 300)}</dd>
      <dt>Now</dt><dd>{PHASES[run.status ?? ''] ?? 'Unknown'}{active ? ` · ${active.name}${active.task ? ` (${truncate(active.task, 60)})` : ''}` : ''}</dd>
      <dt>Tasks</dt><dd>{tasks.length - pending.length - failed.length} done · {pending.length} open{failed.length ? ` · ${failed.length} failed` : ''}{run.revisions > 0 ? ` · ${run.revisions} revision cycle` : ''}</dd>
      <dt>Approval</dt><dd>{decision || 'Not reached yet'}</dd>
      <dt>Open issues</dt><dd>{issues.size ? <ul className="agent-points">{[...issues].map((issue) => <li key={issue}>{truncate(issue, 200)}</li>)}</ul> : 'None recorded'}</dd>
    </dl>
  )
}

type Tab = 'messages' | 'direct' | 'trace' | 'events'

/** The supporting records behind the conversation. The counts here use the same definition of "direct" as the conversation workspace and the agent details. */
function Activity({ run, agent, onClear, tab, onTab, traceTask, onShowMessage }: { run: Run; agent: string | null; onClear: () => void; tab: Tab; onTab: (tab: Tab) => void; traceTask: string | null; onShowMessage: (id: number) => void }) {
  const trace = useRunTrace(run.run_id, runIsLive(run), tab === 'trace')
  const messages: AgentMessage[] = useMemo(() => (run.messages ?? []).filter((m) => !agent || m.sender === agent || m.recipient === agent), [run.messages, agent])
  const directCount = useMemo(() => messages.filter(isDirectMessage).length, [messages])
  const events = useMemo(() => (run.events ?? []).filter((e) => !agent || e.agent === agent), [run.events, agent])
  return (
    <Panel title="Execution details" flush className="activity-panel">
      <div className="activity-tabs" role="tablist" aria-label="Activity views">
        <button type="button" role="tab" id="tab-messages" aria-selected={tab === 'messages'} aria-controls="panel-activity" className="activity-tab" onClick={() => onTab('messages')}>Messages ({messages.length})</button>
        <button type="button" role="tab" id="tab-direct" aria-selected={tab === 'direct'} aria-controls="panel-activity" className="activity-tab" onClick={() => onTab('direct')}>Direct ({directCount})</button>
        <button type="button" role="tab" id="tab-trace" aria-selected={tab === 'trace'} aria-controls="panel-activity" className="activity-tab" onClick={() => onTab('trace')}>Trace</button>
        <button type="button" role="tab" id="tab-events" aria-selected={tab === 'events'} aria-controls="panel-activity" className="activity-tab" onClick={() => onTab('events')}>Events ({events.length})</button>
        {agent ? <button type="button" className="btn btn-sm" onClick={onClear}>Showing {agent} only · show all</button> : null}
      </div>
      <div id="panel-activity" role="tabpanel" aria-labelledby={`tab-${tab}`}>
        {tab === 'messages' ? <MessageFeed messages={messages} />
          : tab === 'direct' ? <DirectExchanges messages={run.messages ?? []} agent={agent} />
          : tab === 'trace' ? (trace.isPending ? <LoadingBlock rows={3} /> : trace.isError ? <ErrorBanner error={trace.error} onRetry={() => void trace.refetch()} title="Could not load the trace." /> : <TraceView trace={trace.data} messages={run.messages ?? []} agent={agent} focusTask={traceTask} onShowMessage={onShowMessage} />)
          : <EventTimeline events={events} />}
      </div>
    </Panel>
  )
}

function Detail({ run }: { run: Run }) {
  const live = runIsLive(run)
  const jobId = run.active_job?.job_id
  const directory = useAgents()
  const infos = directory.data?.agents ?? []
  const availability = Object.fromEntries(infos.map((a) => [a.name, a.availability]))
  const states = run.agent_states ?? []
  const [params, setParams] = useSearchParams()
  // The chosen agent is kept in the address so a refresh or a shared link shows the same view.
  const [picked, setPickedState] = useState<string | null | undefined>(params.get('agent') ?? undefined)
  const setPicked = useCallback((name: string | null | undefined) => {
    setPickedState(name)
    setParams((current) => { const next = new URLSearchParams(current); if (name) next.set('agent', name); else next.delete('agent'); return next }, { replace: true })
  }, [setParams])
  const [tab, setTab] = useState<Tab>('messages')
  const [traceTask, setTraceTask] = useState<string | null>(null)
  const [focus, setFocus] = useState<{ id: number; nonce: number } | null>(null)
  const nonce = useRef(0)
  // Until someone chooses, the inspector follows the agent that needs attention: the one working, waiting or failed.
  const attention = states.find((s) => s.name !== 'Manager' && ['working', 'waiting', 'failed'].includes(s.state))?.name ?? null
  const selected = picked === undefined ? attention : picked
  const runId = run.run_id ?? ''
  const showMessage = useCallback((id: number) => {
    nonce.current += 1
    setFocus({ id, nonce: nonce.current })
    document.getElementById('communication')?.scrollIntoView({ block: 'start', behavior: 'smooth' })
  }, [])
  const openTrace = useCallback((taskId: string) => {
    setTab('trace'); setTraceTask(taskId)
    window.setTimeout(() => document.querySelector('.activity-panel')?.scrollIntoView({ block: 'start', behavior: 'smooth' }), 60)
  }, [])
  return (
    <div className="stack">
      <Panel title="Run overview" actions={<span className="row" style={{ gap: 10 }}><StatusChip status={run.status} variant="icon" label={run.status === 'running' && !live ? 'Running (no job)' : undefined} />{live ? <span className="status status-icon tone-active"><Radio className="status-glyph" size={15} strokeWidth={1.9} aria-hidden="true" /><span className="status-label">Live</span></span> : null}</span>}>
        {run.notes?.demonstration === 'correction_loop' ? (
          <Banner tone="info" title="Demonstration run.">
            One fault was introduced on purpose (a line appended to README.md by the “Demonstration” step) so the Reviewer → Developer correction loop can be seen.
            Every message below is a real message from the real agents; only that one file edit was staged.
          </Banner>
        ) : null}
        <ProjectContextPanel run={run} />
        {jobId ? <div className="overview-job"><div className="label">Active job</div><JobPanel jobId={jobId} /></div> : null}
      </Panel>

      <EngineeringPanel run={run} />

      <Panel title="Agent team" flush actions={<span className="faint">Select an agent to inspect it and filter the conversation</span>}>
        {states.length === 0
          ? <EmptyState title="No agent states recorded for this run">Saved runs from before the agent record was kept do not have them.</EmptyState>
          : <AgentGraph states={states} handoffs={run.handoffs ?? []} messages={run.messages ?? []} availability={availability} selected={selected} onSelect={(name) => setPicked(picked === name ? null : name)} />}
      </Panel>

      {selected ? <Panel title="Agent details"><AgentInspector name={selected} run={run} info={infos.find((a) => a.name === selected)} onShowMessage={showMessage} /></Panel> : null}

      <CommunicationWorkspace run={run} live={live} agent={picked ?? null} onAgent={(name) => setPicked(name)} onOpenTrace={openTrace} focus={focus} onJump={showMessage} />

      <Activity run={run} agent={picked ?? null} onClear={() => setPicked(null)} tab={tab} onTab={setTab} traceTask={traceTask} onShowMessage={showMessage} />

      <Panel title="Outputs">
        <div className="outputs-row">
          <Link className="btn btn-sm" to={`/planning/${runId}`}>Plan</Link>
          {run.status === 'awaiting_approval' ? <Link className="btn btn-sm btn-primary" to={`/approvals/${runId}`}>Decide</Link> : null}
          <Link className="btn btn-sm" to={`/execution/${runId}`}>Execution</Link>
          {run.files.length ? <Link className="btn btn-sm" to={`/files/${runId}`}>Files ({run.files.length})</Link> : null}
          {run.documentation ? <Link className="btn btn-sm" to={`/execution/${runId}#report`}>Documentation</Link> : null}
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
        subtitle="Watch the agents collaborate on one project: who is working, who is asking whom for what, and how it changes the task. Every status, line and message here is a record the backend kept, live and after the run."
        actions={withRun.length > 0 ? <span className="row" style={{ gap: 8 }}><RunPicker entries={withRun} value={runId ?? null} onChange={(id) => navigate(`/orchestrator/${id}`)} />{runId ? <Link className="btn btn-sm" to={`/studio/${runId}`}>Open in Studio</Link> : null}</span> : undefined}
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
