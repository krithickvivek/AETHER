import { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import type { AgentMessage, RunTrace, TraceStep } from '../../api/types'
import { EmptyState } from '../../components/ui/States'
import { StatusChip } from '../../components/ui/Status'
import { formatClock } from '../../lib/format'
import { AgentTag } from './agentMeta'

const ids = (values: number[] | undefined) => (values ?? []).map((id) => `#${id}`).join(', ')

/**
 * The run's communication as tasks: why each agent was started, which recorded results it could build on, how it ended, what it
 * raised and what caused a correction. Every line is a field the backend trace holds; the message ids point into Messages.
 */
export function TraceView({ trace, messages, agent, focusTask = null, onShowMessage }: { trace: RunTrace; messages: AgentMessage[]; agent: string | null; focusTask?: string | null; onShowMessage?: (id: number) => void }) {
  const list = useRef<HTMLOListElement>(null)
  useEffect(() => { if (focusTask) list.current?.querySelector(`[data-task="${focusTask}"]`)?.scrollIntoView({ block: 'center' }) }, [focusTask, trace.steps.length])
  const steps = trace.steps.filter((step) => !agent || step.agent === agent)
  const decisions = trace.decisions.map((id) => messages.find((m) => m.id === id)).filter((m): m is AgentMessage => Boolean(m))
    .filter((m) => !agent || m.sender === agent || m.recipient === agent)
  if (steps.length === 0 && decisions.length === 0) {
    return <EmptyState title="No trace recorded">Tasks and decisions appear here once the Manager assigns work. Runs saved before messages were recorded have no trace.</EmptyState>
  }
  const byId = new Map(messages.map((m) => [m.id, m]))
  return (
    <div className="stack" style={{ gap: 0 }}>
      <ol className="msg-feed" ref={list} aria-label="Execution trace" style={{ listStyle: 'none', margin: 0 }}>
        {steps.map((step: TraceStep) => (
          <li key={step.task_id} className={`msg trace-step${focusTask === step.task_id ? ' is-focus' : ''}`} data-task={step.task_id}>
            <div className="msg-head">
              <AgentTag name={step.agent} />
              <span className="msg-kind">{step.kind === 'revision_request' ? 'Correction' : 'Task'}</span>
              <span className="faint mono">{step.task_id}</span>
              <StatusChip status={step.status} variant="icon" />
              <span className="faint mono msg-time">{formatClock(step.requested_at)}</span>
            </div>
            <div className="msg-summary">{step.title}</div>
            <dl className="kv trace-facts">
              {step.reason ? <><dt>Started because</dt><dd>{step.reason}</dd></> : null}
              {step.caused_by !== null ? <><dt>Caused by</dt><dd className="mono">#{step.caused_by}{byId.get(step.caused_by) ? ` · ${byId.get(step.caused_by)?.summary}` : ''}</dd></> : null}
              {step.inputs.messages?.length ? <><dt>Built on</dt><dd className="mono">{ids(step.inputs.messages)}</dd></> : null}
              <dt>Ended</dt>
              <dd>{step.answered !== null ? <span className="mono">answered in #{step.answered}{step.event !== null ? ` · event ${step.event + 1}` : ''}</span> : <span className="faint">No answer recorded</span>}</dd>
              {(step.direct ?? []).length ? <><dt>Direct exchanges</dt><dd>{(step.direct ?? []).length} direct message(s) between agents during this task, not relayed by the Manager: <span className="mono">{ids(step.direct)}</span></dd></> : null}
              {step.raised.length ? <><dt>Raised</dt><dd>{step.raised.map((id) => byId.get(id)?.summary ?? `#${id}`).join(' · ')}</dd></> : null}
            </dl>
            {onShowMessage ? <div><button type="button" className="comm-link" onClick={() => onShowMessage(step.requested)}>Show this task's conversation (#{step.requested})</button></div> : null}
          </li>
        ))}
      </ol>
      {decisions.length ? (
        <div className="stack" style={{ gap: 6, padding: '12px 18px' }}>
          <div className="label">Decisions and escalations</div>
          <ul className="agent-points" style={{ listStyle: 'none', paddingLeft: 0 }}>
            {decisions.map((m) => <li key={m.id}><span className="faint mono">#{m.id}</span> {m.sender} → {m.recipient}: {m.summary} {m.status ? <span className={`msg-status msg-status-${m.status}`}>{m.status}</span> : null}</li>)}
          </ul>
        </div>
      ) : null}
      <p className="faint" style={{ padding: '0 18px 12px', margin: 0 }}>Numbers refer to messages in the Messages view. <Link to={`/execution/${trace.run_id}`}>Open the Execution record</Link></p>
    </div>
  )
}
