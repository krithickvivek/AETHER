import { ArrowRight } from 'lucide-react'
import type { AgentMessage } from '../../api/types'
import { EmptyState } from '../../components/ui/States'
import { AgentTag } from './agentMeta'

const REPLY: Record<string, string> = { info_request: 'info_response', correction_request: 'correction_result', safety_check: 'safety_decision' }
const WHAT: Record<string, string> = {
  info_request: 'Asked for information', correction_request: 'Sent feedback to correct', safety_check: 'Asked Safety to check', review_request: 'Asked for a review',
}

/**
 * What agents said to each other directly (not through the Manager): who started it, who received it, why, whether the receiver answered,
 * what it answered, and any review or safety intervention it led to. Every row is a stored message pair; nothing is inferred.
 */
export function DirectExchanges({ messages, agent = null }: { messages: AgentMessage[]; agent?: string | null }) {
  const byParent = new Map<number, AgentMessage[]>()
  messages.forEach((m) => { if (m.parent !== null && m.parent !== undefined) byParent.set(m.parent, [...(byParent.get(m.parent) ?? []), m]) })
  const requests = messages.filter((m) => m.direct && m.kind in WHAT && (!agent || m.sender === agent || m.recipient === agent))
  if (requests.length === 0) {
    return <EmptyState title="No direct agent communication">Agents message each other directly when they need information, a review, a correction or a safety check. Nothing like that was recorded.</EmptyState>
  }
  return (
    <ol className="msg-feed" aria-label="Direct agent exchanges" style={{ listStyle: 'none', margin: 0 }}>
      {requests.map((request) => {
        const answer = (byParent.get(request.id) ?? []).find((m) => m.kind === REPLY[request.kind])
        const raised = (byParent.get(request.id) ?? []).filter((m) => m.kind === 'safety_finding' || m.kind === 'escalation')
        const outcome = answer ? (answer.payload.decision ? `Decision: ${String(answer.payload.decision)}` : `Answered (${answer.status})`)
          : request.kind === 'review_request' ? (request.status === 'sent' ? 'Not read yet' : 'Read by the Reviewer') : request.status === 'failed' ? 'No answer (failed or interrupted)' : 'Waiting for an answer'
        return (
          <li key={request.id} className="msg" data-exchange={request.id}>
            <div className="msg-head">
              <AgentTag name={request.sender} /><ArrowRight size={13} aria-hidden="true" className="faint" /><AgentTag name={request.recipient} />
              <span className="msg-kind">{WHAT[request.kind]}</span>
              <span className={`msg-status msg-status-${request.status}`}>{request.status}</span>
              <span className="faint mono">#{request.id}{answer ? ` → #${answer.id}` : ''}</span>
              {request.task_id ? <span className="faint mono" title="The task this happened during">{request.task_id}</span> : null}
            </div>
            <div className="msg-summary">{request.summary}</div>
            <div className="faint">{outcome}{answer?.summary ? ` — ${answer.summary}` : ''}</div>
            {raised.map((m) => <div key={m.id} className="faint">{m.kind === 'escalation' ? 'Escalated to a person' : 'Safety finding'}: {m.summary}</div>)}
          </li>
        )
      })}
    </ol>
  )
}
