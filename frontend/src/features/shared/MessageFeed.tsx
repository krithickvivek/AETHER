import { ArrowRight } from 'lucide-react'
import type { AgentMessage } from '../../api/types'
import { EmptyState } from '../../components/ui/States'
import { formatClock } from '../../lib/format'
import { AgentTag } from './agentMeta'

const KIND_LABEL: Record<AgentMessage['kind'], string> = {
  delegation: 'Task', response: 'Result', decision: 'Decision', approval_request: 'Approval needed', approval: 'Human decision',
  revision_request: 'Revision request', revision_result: 'Revision result', notice: 'Notice', issue: 'Issue raised', clarification_request: 'Question for you', escalation: 'Escalation',
  info_request: 'Information request', info_response: 'Information reply', review_request: 'Review request', correction_request: 'Correction request',
  correction_result: 'Correction result', safety_check: 'Safety check', safety_decision: 'Safety decision', safety_finding: 'Safety finding',
}

/** The agents' recorded communication, in order. Every row is a message the Manager really stored; nothing is generated here. */
export function MessageFeed({ messages }: { messages: AgentMessage[] }) {
  if (messages.length === 0) {
    return <EmptyState title="No agent communication recorded">Messages appear here when the Manager delegates work, an agent answers, or a decision is made.</EmptyState>
  }
  return (
    <ol className="msg-feed" aria-label="Agent communication" style={{ listStyle: 'none', margin: 0 }}>
      {messages.map((message) => (
        <li key={message.id} className={`msg msg-${message.kind}`}>
          <div className="msg-head">
            <AgentTag name={message.sender} />
            <ArrowRight size={13} aria-hidden="true" className="faint" />
            <AgentTag name={message.recipient} />
            <span className="msg-kind">{KIND_LABEL[message.kind]}</span>
            {message.direct ? <span className="msg-direct" title="Sent from one agent to another; the Manager did not relay it">Direct</span> : null}
            {message.status ? <span className={`msg-status msg-status-${message.status}`}>{message.status}</span> : null}
            {message.task_id ? <span className="faint mono">{message.task_id}</span> : null}
            <span className="faint mono" title="Message number">#{message.id}</span>
            {message.parent !== null && message.parent !== undefined ? <span className="faint mono" title="This message answers or follows from">↳ #{message.parent}</span> : null}
            <span className="faint mono msg-time">{formatClock(message.time)}</span>
          </div>
          <div className="msg-summary">{message.summary}</div>
          {Object.keys(message.payload).length > 0 ? (
            <details className="msg-payload"><summary className="faint">Details</summary><pre className="faint">{JSON.stringify(message.payload, null, 2)}</pre></details>
          ) : null}
        </li>
      ))}
    </ol>
  )
}
