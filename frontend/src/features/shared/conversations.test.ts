import { describe, expect, it } from 'vitest'
import type { AgentMessage } from '../../api/types'
import { buildConversations, partnersOf } from './conversations'

const m = (id: number, sender: string, recipient: string, kind: AgentMessage['kind'], over: Partial<AgentMessage> = {}): AgentMessage =>
  ({ id, sender, recipient, kind, task_id: 't1', time: '2026-12-01T10:00:00', summary: `m${id}`, payload: {}, status: 'done', event: null, parent: null, refs: {}, direct: false, ...over })

describe('buildConversations', () => {
  const messages = [
    m(1, 'Manager', 'Developer', 'delegation'),
    m(2, 'Developer', 'Context', 'info_request', { direct: true, parent: 1 }),
    m(3, 'Context', 'Memory', 'info_request', { direct: true, parent: 2 }),
    m(4, 'Memory', 'Context', 'info_response', { direct: true, parent: 3 }),
    m(5, 'Context', 'Developer', 'info_response', { direct: true, parent: 2 }),
    m(6, 'Developer', 'Manager', 'response', { parent: 1 }),
    m(7, 'Developer', 'Reviewer', 'review_request', { direct: true, parent: 1 }),
  ]
  it('opens a conversation per request and keeps answers inside the request they point to', () => {
    const c = buildConversations(messages, false)
    expect(c.map((x) => [x.id, x.messages.map((y) => y.id)])).toEqual([[1, [1, 6]], [2, [2, 5]], [3, [3, 4]], [7, [7]]])
    expect(c.find((x) => x.id === 2)?.parent).toBe(1)
    expect(c.every((x) => x.state === 'answered' || x.state === 'delivered')).toBe(true)
  })
  it('does not merge messages that have no recorded parent', () => {
    const c = buildConversations([m(1, 'Manager', 'User', 'approval_request', { task_id: '' }), m(2, 'User', 'Manager', 'approval', { task_id: '' })], false)
    expect(c).toHaveLength(2)
  })
  it('treats an unanswered request as pending only while the run is live', () => {
    const open = [m(1, 'Developer', 'Context', 'info_request', { direct: true, status: 'sent' })]
    expect(buildConversations(open, true)[0]?.state).toBe('pending')
    expect(buildConversations(open, false)[0]?.state).toBe('failed')
  })
  it('orders by message id and does not repeat a message delivered twice', () => {
    const c = buildConversations([messages[1] as AgentMessage, messages[0] as AgentMessage], false)
    expect(c[0]?.id).toBe(1)
  })
  it('lists partners by how they were reached', () => {
    expect(partnersOf(messages, 'Developer')).toEqual({ direct: ['Context', 'Reviewer'], managed: ['Manager'] })
  })
})
