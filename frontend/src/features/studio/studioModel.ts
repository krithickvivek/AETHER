import type { AgentHandoff, AgentMessage, AgentRunState, Run } from '../../api/types'
import type { Tone } from '../../lib/format'

/**
 * The Orchestration Studio's picture of one execution, derived only from records the backend kept: the agents the Manager planned (and what each
 * waited for), their recorded state, the Manager's delegations, the hand-offs between agents, the approvals, the events. Nothing is invented:
 * no percentage, no edge without a record, no node for an agent that is not part of the run.
 */
export type StudioState = 'queued' | 'running' | 'waiting' | 'completed' | 'failed' | 'blocked' | 'skipped' | 'awaiting_approval' | 'approved' | 'rejected'

export const STATE_LABEL: Record<StudioState, string> = {
  queued: 'Queued', running: 'Running', waiting: 'Waiting', completed: 'Completed', failed: 'Failed', blocked: 'Blocked', skipped: 'Skipped',
  awaiting_approval: 'Awaiting approval', approved: 'Approved', rejected: 'Rejected',
}
export const STATE_TONE: Record<StudioState, Tone> = {
  queued: 'idle', running: 'active', waiting: 'wait', completed: 'done', failed: 'fail', blocked: 'fail', skipped: 'idle', awaiting_approval: 'wait', approved: 'done', rejected: 'fail',
}

export interface StudioNode {
  id: string
  kind: 'agent' | 'approval'
  label: string
  state: StudioState
  detail: string
  layer: number
  row: number
  lastAction: string
  task: string
  attempts: { current: number; total: number } | null   // read from the recorded event text "(attempt n of m)"; null when no retry was ever recorded
  dependsOn: string[]
}

export interface StudioEdge {
  id: string
  source: string
  target: string
  kind: 'handoff' | 'delegation'
  status: 'handed_off' | 'waiting' | 'blocked' | 'delegated'
  messageId: number | null
}

export interface Studio {
  nodes: StudioNode[]
  edges: StudioEdge[]
  counts: Record<'completed' | 'running' | 'failed' | 'blocked' | 'queued' | 'waiting' | 'skipped', number>
  agentTotal: number
  awaitingApproval: boolean
}

const ATTEMPT = /\(attempt (\d+) of (\d+)\)/

function agentState(state: AgentRunState, blockedTargets: Set<string>): StudioState {
  switch (state.state) {
    case 'working': return 'running'
    case 'waiting': return 'waiting'
    case 'completed': return 'completed'
    case 'failed': return 'failed'
    case 'skipped': return blockedTargets.has(state.name) ? 'blocked' : 'skipped'
    case 'unavailable': return 'blocked'
    default: return 'queued'   // "queued" and an in-run "idle" agent: planned, not started
  }
}

/** Longest dependency chain, so every agent sits to the right of everything it waited for. Cycles cannot occur in a recorded plan; a guard stops one anyway. */
function layers(names: string[], deps: Map<string, string[]>, root: string | null): Map<string, number> {
  const memo = new Map<string, number>()
  const visit = (name: string, trail: Set<string>): number => {
    if (memo.has(name)) return memo.get(name) as number
    if (trail.has(name)) return 0
    trail.add(name)
    const inside = (deps.get(name) ?? []).filter((d) => names.includes(d))
    const base = root && name !== root ? 1 : 0
    const value = inside.length ? 1 + Math.max(...inside.map((d) => visit(d, trail))) : base
    trail.delete(name)
    memo.set(name, value)
    return value
  }
  names.forEach((n) => visit(n, new Set()))
  return memo
}

export function buildStudio(run: Run): Studio {
  const inRun = run.agent_states.filter((s) => s.in_run)
  const names = inRun.map((s) => s.name)
  const handoffs: AgentHandoff[] = run.handoffs.filter((h) => names.includes(h.source) && names.includes(h.target))
  const blockedTargets = new Set(handoffs.filter((h) => h.status === 'blocked').map((h) => h.target))
  const deps = new Map<string, string[]>()
  inRun.forEach((s) => deps.set(s.name, s.depends_on))
  handoffs.forEach((h) => deps.set(h.target, [...new Set([...(deps.get(h.target) ?? []), h.source])]))
  const root = names.includes('Manager') ? 'Manager' : null
  const depth = layers(names, deps, root)

  const attempts = new Map<string, { current: number; total: number }>()
  for (const event of run.events ?? []) {
    const m = ATTEMPT.exec(event.action)
    if (m) attempts.set(event.agent, { current: Number(m[1]), total: Number(m[2]) })
  }
  const rowOf = new Map<number, number>()
  const nodes: StudioNode[] = inRun.map((s) => {
    const layer = depth.get(s.name) ?? 0
    const row = rowOf.get(layer) ?? 0
    rowOf.set(layer, row + 1)
    return {
      id: s.name, kind: 'agent', label: s.name, state: agentState(s, blockedTargets), detail: s.detail, layer, row, lastAction: s.last_action, task: s.task,
      attempts: attempts.get(s.name) ?? null, dependsOn: s.depends_on,
    }
  })

  const edges: StudioEdge[] = handoffs.map((h) => ({ id: `h:${h.source}>${h.target}`, source: h.source, target: h.target, kind: 'handoff', status: h.status, messageId: h.message_id }))
  const seen = new Set(edges.map((e) => `${e.source}>${e.target}`))
  const delegations = run.messages.filter((m: AgentMessage) => m.kind === 'delegation' && m.sender === 'Manager' && names.includes(m.recipient) && names.includes('Manager'))
  for (const m of delegations) {
    const key = `Manager>${m.recipient}`
    if (!seen.has(key) && m.recipient !== 'Manager') {
      seen.add(key)
      edges.push({ id: `d:${key}`, source: 'Manager', target: m.recipient, kind: 'delegation', status: 'delegated', messageId: m.id })
    }
  }

  // Approval checkpoints are decisions the person makes, shown as their own nodes with no invented edges.
  const decided = new Map(run.approvals.map((a) => [a.checkpoint, a]))
  const awaiting = run.status === 'awaiting_approval' && !decided.has('A')
  const approvalNodes: StudioNode[] = []
  const lastLayer = Math.max(0, ...nodes.map((n) => n.layer))
  decided.forEach((a, checkpoint) => approvalNodes.push({
    id: `approval:${checkpoint}`, kind: 'approval', label: `Checkpoint ${checkpoint}`, state: a.decision === 'approved' ? 'approved' : a.decision === 'rejected' ? 'rejected' : 'completed',
    detail: `${a.decision}${a.note ? `: ${a.note}` : ''}`, layer: lastLayer + 1, row: approvalNodes.length, lastAction: '', task: '', attempts: null, dependsOn: [],
  }))
  if (awaiting) {
    approvalNodes.push({ id: 'approval:A', kind: 'approval', label: 'Checkpoint A', state: 'awaiting_approval', detail: 'Waiting for your decision before anything is built or changed.',
      layer: lastLayer + 1, row: approvalNodes.length, lastAction: '', task: '', attempts: null, dependsOn: [] })
  }

  const all = [...nodes, ...approvalNodes]
  const counts = { completed: 0, running: 0, failed: 0, blocked: 0, queued: 0, waiting: 0, skipped: 0 }
  nodes.forEach((n) => { if (n.state in counts) counts[n.state as keyof typeof counts] += 1 })
  return { nodes: all, edges, counts, agentTotal: nodes.length, awaitingApproval: awaiting }
}

export const NODE_W = 188
export const NODE_H = 64
export const COL_GAP = 84
export const ROW_GAP = 28
export const PAD = 24

export const nodeX = (n: StudioNode) => PAD + n.layer * (NODE_W + COL_GAP)
export const nodeY = (n: StudioNode) => PAD + n.row * (NODE_H + ROW_GAP)

export function canvasSize(nodes: StudioNode[]): { width: number; height: number } {
  const layersCount = Math.max(1, ...nodes.map((n) => n.layer + 1))
  const rows = Math.max(1, ...nodes.map((n) => n.row + 1))
  return { width: PAD * 2 + layersCount * NODE_W + (layersCount - 1) * COL_GAP, height: PAD * 2 + rows * NODE_H + (rows - 1) * ROW_GAP }
}
