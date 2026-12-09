import type { AgentMessage } from '../../api/types'

/**
 * How the run's stored messages are read as conversations. Nothing here is generated: a conversation is a request plus the stored messages
 * whose `parent` points into it. Messages with no recorded parent are never merged with others (the backend gave no evidence they belong together).
 */

/** Kinds that open an exchange; everything else with a parent is an answer, a finding or a follow-up inside the exchange it points to. */
export const REQUEST_KINDS: ReadonlySet<string> = new Set(['delegation', 'revision_request', 'info_request', 'correction_request', 'safety_check', 'review_request'])
export const REPLY_KINDS: Record<string, string> = { info_request: 'info_response', correction_request: 'correction_result', safety_check: 'safety_decision', delegation: 'response', revision_request: 'revision_result' }

export type Category = 'request' | 'response' | 'review' | 'notice' | 'escalation' | 'blocked' | 'decision'

export const CATEGORY_LABEL: Record<Category, string> = {
  request: 'Request', response: 'Response', review: 'Review feedback', notice: 'Notification', escalation: 'Escalation', blocked: 'Blocked or failed', decision: 'Decision',
}

export const KIND_LABEL: Record<AgentMessage['kind'], string> = {
  delegation: 'Task', response: 'Result', decision: 'Decision', approval_request: 'Approval needed', approval: 'Human decision',
  revision_request: 'Revision request', revision_result: 'Revision result', notice: 'Notice', issue: 'Issue raised', clarification_request: 'Question for you', escalation: 'Escalation',
  info_request: 'Information request', info_response: 'Information reply', review_request: 'Review request', correction_request: 'Correction request',
  correction_result: 'Correction result', safety_check: 'Safety check', safety_decision: 'Safety decision', safety_finding: 'Safety finding',
}

/** True when the message could not do its job: it failed, was declined or skipped, or Safety refused the action it was asked about. */
export const isBlocked = (m: AgentMessage): boolean =>
  m.status === 'failed' || m.status === 'declined' || m.status === 'skipped' || (m.kind === 'safety_decision' && ['block', 'blocked'].includes(String(m.payload.decision ?? '').toLowerCase()))

export function categoryOf(m: AgentMessage): Category {
  if (isBlocked(m)) return 'blocked'
  switch (m.kind) {
    case 'escalation': case 'clarification_request': case 'safety_finding': return 'escalation'
    case 'review_request': case 'correction_request': case 'correction_result': case 'revision_request': case 'revision_result': case 'issue': return 'review'
    case 'notice': return 'notice'
    case 'approval': case 'approval_request': case 'decision': case 'safety_decision': return 'decision'
    case 'delegation': case 'info_request': case 'safety_check': return 'request'
    default: return 'response'
  }
}

/** The one definition of "direct" used by every count in the Orchestrator. */
export const isDirectMessage = (m: AgentMessage): boolean => m.direct === true

export interface Conversation {
  id: number                       // the id of the message that opened it
  messages: AgentMessage[]         // in the order they were stored
  parties: [string, string]        // sender and recipient of the opening message
  direct: boolean                  // the opening message went from one agent to another without the Manager
  task_id: string
  parent: number | null            // the message this exchange grew out of (for example the task delegation a direct request was made during)
  state: 'answered' | 'pending' | 'failed' | 'delivered' | 'single'
  escalated: boolean
  first: string
  last: string
}

/** Conversations in the order they began. `live` decides whether an unanswered request is "pending" (still running) or "failed". */
export function buildConversations(messages: AgentMessage[], live: boolean): Conversation[] {
  const byId = new Map(messages.map((m) => [m.id, m]))
  const owner = new Map<number, number>()      // message id -> id of the conversation it belongs to
  const sorted = [...messages].sort((a, b) => a.id - b.id)
  const order: number[] = []
  const bucket = new Map<number, AgentMessage[]>()
  for (const m of sorted) {
    const parent = m.parent !== null && m.parent !== undefined ? byId.get(m.parent) : undefined
    const opens = !parent || REQUEST_KINDS.has(m.kind)
    const id = opens ? m.id : (owner.get(parent.id) ?? m.id)
    owner.set(m.id, id)
    if (!bucket.has(id)) { bucket.set(id, []); order.push(id) }
    bucket.get(id)?.push(m)
  }
  return order.flatMap((id) => {
    const list = bucket.get(id) ?? []
    const root = list[0]
    if (!root) return []
    const reply = REPLY_KINDS[root.kind]
    const answer = reply ? list.find((m, i) => i > 0 && m.kind === reply) : undefined
    const failed = list.some(isBlocked)
    let state: Conversation['state']
    if (!REQUEST_KINDS.has(root.kind)) state = failed ? 'failed' : 'single'
    else if (answer) state = isBlocked(answer) ? 'failed' : 'answered'
    else if (!reply) state = failed ? 'failed' : 'delivered'            // a one-way request (a review request) has no reply to wait for
    else if (root.status === 'failed' || root.status === 'declined') state = 'failed'
    else state = live && (root.status === 'sent' || root.status === 'waiting') ? 'pending' : 'failed'
    return [{
      id, messages: list, parties: [root.sender, root.recipient], direct: isDirectMessage(root), task_id: list.find((m) => m.task_id)?.task_id ?? '',
      parent: root.parent ?? null, state, escalated: list.some((m) => categoryOf(m) === 'escalation'), first: root.time, last: list[list.length - 1]?.time ?? root.time,
    }]
  })
}

export const STATE_LABEL: Record<Conversation['state'], string> = {
  answered: 'Answered', pending: 'Waiting for an answer', failed: 'No answer / failed', delivered: 'Delivered', single: 'Recorded',
}

/** The agents `name` exchanged messages with, split by how: directly, or through the Manager. */
export function partnersOf(messages: AgentMessage[], name: string): { direct: string[]; managed: string[] } {
  const direct = new Set<string>(), managed = new Set<string>()
  for (const m of messages) {
    if (m.sender !== name && m.recipient !== name) continue
    const other = m.sender === name ? m.recipient : m.sender
    ;(isDirectMessage(m) ? direct : managed).add(other)
  }
  return { direct: [...direct], managed: [...managed] }
}
