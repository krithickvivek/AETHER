import { CheckCheck, Code2, Compass, PencilRuler } from 'lucide-react'
import type { ReactNode } from 'react'
import type { EventView, Run } from '../../api/types'
import { labelOf, toneOf, type Tone } from '../../lib/format'
import { runStateView } from './agentMeta'

export interface NodeState { tone: Tone; status: string; detail: string }

/** An agent's state from its latest recorded event. An agent with no events has simply not been reached. */
export function agentState(events: EventView[], agent: string): NodeState {
  const own = events.filter((event) => event.agent === agent)
  const last = own[own.length - 1]
  if (!last) return { tone: 'idle', status: 'Not reached', detail: 'No activity recorded' }
  return { tone: toneOf(last.status), status: labelOf(last.status), detail: last.action }
}

/** The Approval step comes from the API's own progress strip, never from guessing. */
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

/** The four-stage summary used on the Dashboard: Manager, Planner, Approval, Developer. */
export function Flow({ run }: { run: Run }) {
  const events = run.events ?? []
  // The Manager's last event is a snapshot of one step (often "waiting at Checkpoint A"); when the API gives the run-level state, use it.
  const coordinated = (run.agent_states ?? []).find((item) => item.name === 'Manager')
  const manager: NodeState = coordinated ? { ...runStateView(coordinated.state), status: runStateView(coordinated.state).label, detail: coordinated.detail || coordinated.last_action } : agentState(events, 'Manager')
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
