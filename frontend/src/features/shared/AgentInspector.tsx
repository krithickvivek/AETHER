import { Link } from 'react-router-dom'
import type { AgentInfo, AgentMessage, Run } from '../../api/types'
import { ToneStatus } from '../../components/ui/Status'
import { formatClock, truncate } from '../../lib/format'
import { AGENT_ICONS, AVAILABILITY, nodeView } from './agentMeta'
import { isDirectMessage, partnersOf } from './conversations'

const points = (items: string[], empty: string) => (items.length ? <ul className="agent-points">{items.map((item) => <li key={item}>{item}</li>)}</ul> : <span className="faint">{empty}</span>)
const brief = (payload: Record<string, unknown>) => truncate(JSON.stringify(payload), 160)

/** Everything known about one agent in one run: its job, its availability now, what it was given, what it returned and what it did. */
export function AgentInspector({ name, run, info, onShowMessage }: { name: string; run: Run; info: AgentInfo | undefined; onShowMessage?: (id: number) => void }) {
  const state = (run.agent_states ?? []).find((item) => item.name === name)
  const view = nodeView(state, info?.availability)
  const Icon = AGENT_ICONS[name]
  const messages: AgentMessage[] = run.messages ?? []
  const received = [...messages].reverse().find((m) => m.recipient === name && (m.kind === 'delegation' || m.kind === 'revision_request'))
  const returned = [...messages].reverse().find((m) => m.sender === name && (m.kind === 'response' || m.kind === 'revision_result'))
  const raised = messages.filter((m) => m.sender === name && (m.kind === 'issue' || m.kind === 'clarification_request'))
  const mine = messages.filter((m) => m.sender === name || m.recipient === name)
  const directMine = mine.filter(isDirectMessage)
  const partners = partnersOf(messages, name)
  const events = (run.events ?? []).filter((event) => event.agent === name)
  const availability = info ? AVAILABILITY[info.availability] : null
  return (
    <div className="stack" style={{ gap: 14 }} aria-label={`${name} details`}>
      <div className="spread">
        <div className="row" style={{ gap: 10 }}>{Icon ? <span className="agent-icon" aria-hidden="true"><Icon size={18} /></span> : null}<h3 style={{ fontSize: 16 }}>{name}</h3></div>
        <ToneStatus tone={view.tone} label={view.label} variant="tonal" />
      </div>
      {info ? <p className="muted">{info.role}</p> : null}
      <dl className="kv">
        <dt>In this run</dt><dd>{state?.in_run ? `${view.label}${state.detail ? `: ${truncate(state.detail, 140)}` : ''}` : 'Not involved in this run'}</dd>
        <dt>Current task</dt><dd>{state?.task || 'None'}</dd>
        <dt>Waited for</dt><dd>{state && state.depends_on.length ? state.depends_on.join(', ') : 'Nothing'}</dd>
        <dt>Availability now</dt><dd>{availability ? `${availability.label}: ${info?.availability_reason ?? ''}` : 'Unknown'}</dd>
        {info ? <><dt>Responsibilities</dt><dd>{points(info.responsibilities, 'None recorded')}</dd>
          <dt>Receives</dt><dd>{points(info.inputs, 'Nothing')}</dd>
          <dt>Produces</dt><dd>{points(info.outputs, 'Nothing')}</dd></> : null}
        <dt>Was given</dt><dd className="mono">{received ? `${received.task_id || received.kind}: ${brief(received.payload)}` : 'No task recorded'}</dd>
        <dt>Returned</dt><dd className="mono">{returned ? `${returned.status}: ${brief(returned.payload)}` : 'No result recorded'}</dd>
        <dt>Messages</dt><dd>{mine.length} in this run · {directMine.length} direct (agent to agent), {mine.length - directMine.length} through the Manager or the person{directMine[0] && onShowMessage ? <> · <button type="button" className="comm-link" onClick={() => onShowMessage(directMine[0]?.id ?? 0)}>show the first, #{directMine[0]?.id}</button></> : null}</dd>
        {partners.direct.length || partners.managed.length ? <><dt>Talks to</dt><dd>{partners.direct.length ? `Directly: ${partners.direct.join(', ')}` : 'No direct partners'}{partners.managed.length ? ` · Through the Manager: ${partners.managed.join(', ')}` : ''}</dd></> : null}
        {raised.length ? <><dt>Raised</dt><dd>{points(raised.map((m) => `${m.kind === 'issue' ? 'Issue' : 'Question'}: ${m.summary}`), '')}</dd></> : null}
      </dl>
      {events.length ? (
        <div className="stack" style={{ gap: 4 }}>
          <div className="label">Activity</div>
          <ul className="agent-points" style={{ listStyle: 'none', paddingLeft: 0 }}>
            {events.map((event, index) => <li key={`${event.time}-${index}`}><span className="mono faint">{formatClock(event.time)}</span> {event.action}: {event.status}{event.detail ? ` (${truncate(event.detail, 100)})` : ''}</li>)}
          </ul>
        </div>
      ) : null}
      <Link className="btn btn-sm" to={`/agents/${encodeURIComponent(name)}?run=${run.run_id ?? ''}`}>Open in Agents</Link>
    </div>
  )
}
