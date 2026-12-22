import { BookText, Blocks, Brain, Bug, Library, ScanSearch, ShieldAlert, Code2, Compass, Database, FileText, FlaskConical, Gauge, PencilRuler, SearchCheck, ShieldCheck, Beaker, type LucideIcon } from 'lucide-react'
import type { Tone } from '../../lib/format'

/** One icon per agent, so an agent looks the same on the Agents page, the Orchestrator and the message feed. */
export const AGENT_ICONS: Record<string, LucideIcon> = {
  Manager: Compass, Planner: PencilRuler, Architect: Blocks, Developer: Code2, Reviewer: SearchCheck, Tester: FlaskConical, Documentation: BookText, Context: ScanSearch, Memory: Library, Safety: ShieldAlert, Debugger: Bug,
  'Dataset Intelligence': Database, 'ML Planning': Brain, Experimentation: Beaker, 'Model Evaluation': Gauge, Verification: ShieldCheck, 'Engineering Report': FileText,
}

const FALLBACK = { tone: 'idle' as Tone, label: 'Unknown' }
export const SOFTWARE_AGENTS = ['Manager', 'Planner', 'Architect', 'Developer', 'Reviewer', 'Tester', 'Documentation'] as const
/** Agents that answer other agents' direct requests; the Manager does not schedule them, so they appear in a run only when they acted. */
export const SERVICE_AGENTS = ['Context', 'Memory', 'Safety', 'Debugger'] as const

/** How an agent's state in a run is shown. `unavailable` is amber, not green: the agent could not do its job. */
export const RUN_STATE: Record<string, { tone: Tone; label: string }> = {
  idle: { tone: 'idle', label: 'Idle' }, queued: { tone: 'wait', label: 'Queued' }, working: { tone: 'active', label: 'Working' }, waiting: { tone: 'wait', label: 'Waiting for you' },
  completed: { tone: 'done', label: 'Completed' }, failed: { tone: 'fail', label: 'Failed' }, skipped: { tone: 'idle', label: 'Not run' },
  unavailable: { tone: 'wait', label: 'Unavailable' },
}

/** Whether an agent can run on this computer now (not the same as whether it is built). */
export const AVAILABILITY: Record<string, { tone: Tone; label: string }> = {
  available: { tone: 'done', label: 'Available' }, disabled: { tone: 'idle', label: 'Switched off' },
  unavailable: { tone: 'wait', label: 'Unavailable' }, planned: { tone: 'idle', label: 'Planned' },
}

/** The label for one agent in a given run, combining its run state with whether it took part and whether it is switched off now. */
export function nodeView(state: { state: string; in_run: boolean } | undefined, availability: string | undefined): { tone: Tone; label: string; key: string } {
  if (!state || (!state.in_run && state.state === 'idle')) {
    return availability === 'disabled' ? { tone: 'idle', label: 'Switched off', key: 'off' } : { tone: 'idle', label: 'Not involved', key: 'none' }
  }
  const view = runStateView(state.state)
  return { tone: view.tone, label: view.label, key: state.state }
}

export const runStateView = (state: string): { tone: Tone; label: string } => RUN_STATE[state] ?? FALLBACK
export const availabilityView = (availability: string): { tone: Tone; label: string } => AVAILABILITY[availability] ?? FALLBACK

/** An agent's name with its icon, the same everywhere an agent is named. People (the "User") get no icon. */
export function AgentTag({ name }: { name: string }) {
  const Icon = AGENT_ICONS[name]
  return <span className="tag">{Icon ? <Icon size={12} aria-hidden="true" style={{ marginRight: 5 }} /> : null}{name}</span>
}
