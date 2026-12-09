import { Bot } from 'lucide-react'
import type { AgentHandoff, AgentMessage, AgentRunState } from '../../api/types'
import { truncate } from '../../lib/format'
import { AGENT_ICONS, SERVICE_AGENTS, SOFTWARE_AGENTS, nodeView } from './agentMeta'
import { partnersOf } from './conversations'

const BASE = ['Manager', ...SOFTWARE_AGENTS.filter((name) => name !== 'Manager')]
const STEP = 100          // viewBox units per column
const BAND = 64           // height of the arc band above and below the nodes

/** An arc between two columns, bowing away from the nodes. `up` arcs sit above the row, the others below it. */
function arc(columns: string[], from: string, to: string, up: boolean): string {
  const centre = (name: string) => columns.indexOf(name) * STEP + STEP / 2
  const x1 = centre(from), x2 = centre(to)
  const lift = Math.min(BAND - 6, 14 + Math.abs(x2 - x1) / STEP * 12)
  const y0 = up ? BAND : 0, y1 = up ? BAND - lift : lift
  return `M ${x1} ${y0} C ${x1} ${y1}, ${x2} ${y1}, ${x2} ${y0}`
}

interface Props {
  states: AgentRunState[]
  handoffs: AgentHandoff[]
  messages: AgentMessage[]
  availability: Record<string, string>
  selected: string | null
  onSelect: (name: string | null) => void
}

/**
 * The agents of one run. Every line comes from a backend record:
 *  - arcs above the row are dependencies between agents: solid once the hand-off was recorded (a task was delegated after the
 *    previous agent's result), dashed while waiting, red when the source failed or was skipped;
 *  - arcs below the row are the Manager's recorded delegations; the one for a task that is still open is animated.
 * Nothing is drawn for an agent that is not part of the run.
 */
export function AgentGraph({ states, handoffs, messages, availability, selected, onSelect }: Props) {
  const byName = new Map(states.map((state) => [state.name, state]))
  // The Memory, Context and Safety agents are drawn only in a run where they acted; the others are always there.
  const COLUMNS = [...BASE, ...SERVICE_AGENTS.filter((name) => byName.get(name)?.in_run)]
  const direct = new Map<string, AgentMessage>()   // one line per pair of agents that exchanged direct requests
  messages.filter((m) => m.direct && !m.kind.endsWith('_response') && !m.kind.endsWith('_decision') && m.kind !== 'correction_result' && m.kind !== 'safety_finding'
    && COLUMNS.includes(m.sender) && COLUMNS.includes(m.recipient)).forEach((m) => direct.set(`${m.sender}>${m.recipient}`, m))
  const delegations = messages.filter((m) => m.kind === 'delegation' && m.sender === 'Manager')
  const last = messages[messages.length - 1]
  const latest = new Set(last ? [last.sender, last.recipient] : [])
  const delegated = new Map<string, AgentMessage>()
  delegations.forEach((message) => delegated.set(message.recipient, message))
  const partners = selected ? partnersOf(messages, selected) : null
  const answered = new Set(messages.filter((m) => m.kind === 'response').map((m) => m.task_id))

  return (
    <div className="agent-graph" role="group" aria-label="Agent collaboration graph">
      <svg className="graph-band graph-up" viewBox={`0 0 ${COLUMNS.length * STEP} ${BAND}`} aria-hidden="true">
        {handoffs.filter((h) => byName.get(h.source)?.in_run && byName.get(h.target)?.in_run).map((h) => (
          <path key={`${h.source}-${h.target}`} d={arc(COLUMNS, h.source, h.target, true)} className={`edge edge-${h.status}`} data-edge={`${h.source}>${h.target}`} data-status={h.status} />
        ))}
      </svg>
      <div className={`graph-nodes${COLUMNS.length > 7 ? ' graph-dense' : ''}`} style={{ ['--graph-cols' as string]: COLUMNS.length }}>
        {COLUMNS.map((name) => {
          const state = byName.get(name)
          const view = nodeView(state, availability[name])
          const Icon = AGENT_ICONS[name] ?? Bot
          const task = delegated.get(name)
          return (
            <button key={name} type="button" className={`graph-node tone-${view.tone}${selected === name ? ' is-selected' : ''}${latest.has(name) ? ' is-latest' : ''}${partners?.direct.includes(name) ? ' is-partner' : partners?.managed.includes(name) ? ' is-managed-partner' : ''}${partners && selected !== name && !partners.direct.includes(name) && !partners.managed.includes(name) ? ' is-dim' : ''}`}
              data-agent={name} data-state={view.key} aria-pressed={selected === name} aria-label={`${name}: ${view.label}`} onClick={() => onSelect(name)}>
              <span className="graph-icon" aria-hidden="true"><Icon size={18} /></span>
              <span className="graph-name">{name}</span>
              <span className="graph-state">{view.label}</span>
              {state?.task ? <span className="graph-sub">{truncate(state.task, 48)}</span>
                : task ? <span className="graph-sub">Task {task.task_id}{answered.has(task.task_id) ? ' answered' : ''}</span>
                : state && state.depends_on.length > 0 && view.key === 'queued' ? <span className="graph-sub">Needs {state.depends_on.join(', ')}</span> : null}
            </button>
          )
        })}
      </div>
      <svg className="graph-band graph-down" viewBox={`0 0 ${COLUMNS.length * STEP} ${BAND}`} aria-hidden="true">
        {[...delegated.entries()].filter(([name]) => name !== 'Manager').map(([name, message]) => (
          <path key={name} d={arc(COLUMNS, 'Manager', name, false)} className={`edge edge-delegation${answered.has(message.task_id) ? '' : ' edge-open'}`} data-edge={`Manager>${name}`} data-status={answered.has(message.task_id) ? 'answered' : 'open'} />
        ))}
        {[...direct.entries()].map(([key, message]) => (
          <path key={key} d={arc(COLUMNS, message.sender, message.recipient, false)} className={`edge edge-direct${selected && (message.sender === selected || message.recipient === selected) ? ' edge-hot' : ''}${selected && message.sender !== selected && message.recipient !== selected ? ' edge-dim' : ''}`} data-edge={`${message.sender}>${message.recipient}`} data-status="direct" />
        ))}
      </svg>
      <p className="graph-legend faint">
        Above: hand-offs between agents (solid = recorded, dashed = waiting, red = blocked). Below: tasks the Manager delegated (animated = still open, Manager-mediated) and messages agents sent each other directly (darker lines, not relayed by the Manager). Select an agent to highlight who it talks to. Lines appear only when the backend recorded them.
      </p>
    </div>
  )
}
