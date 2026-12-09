import { ArrowDown, ArrowRight, ChevronDown, ChevronRight, CornerDownRight, ListTree, Radio } from 'lucide-react'
import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import type { AgentMessage, Run } from '../../api/types'
import { EmptyState } from '../../components/ui/States'
import { formatClock, plural } from '../../lib/format'
import { AGENT_ICONS, AgentTag } from './agentMeta'
import { CATEGORY_LABEL, KIND_LABEL, STATE_LABEL, buildConversations, categoryOf, isBlocked, isDirectMessage, type Conversation } from './conversations'

type Filter = 'all' | 'direct' | 'manager' | 'attention'
const FILTERS: { key: Filter; label: string; hint: string }[] = [
  { key: 'all', label: 'All', hint: 'Every recorded message' },
  { key: 'direct', label: 'Direct', hint: 'Agent to agent, not relayed by the Manager' },
  { key: 'manager', label: 'Manager', hint: 'Sent to or from the Manager or the person' },
  { key: 'attention', label: 'Escalations & blocked', hint: 'Escalations, refused or failed messages' },
]

const matchesFilter = (m: AgentMessage, filter: Filter): boolean =>
  filter === 'all' || (filter === 'direct' ? isDirectMessage(m) : filter === 'manager' ? !isDirectMessage(m) : isBlocked(m) || categoryOf(m) === 'escalation')

const pairLabel = (c: Conversation) => `${c.parties[0]} ↔ ${c.parties[1]}`

interface Props {
  run: Run
  live: boolean
  agent: string | null
  onAgent: (name: string | null) => void
  /** Ask the page to show this task in the Trace. */
  onOpenTrace: (taskId: string) => void
  /** A message to scroll to and highlight (set by the Trace or the agent details); `nonce` makes the same id work twice. */
  focus: { id: number; nonce: number } | null
  /** Jump to a related message (the page owns `focus`). */
  onJump: (id: number) => void
}

/**
 * The agents' conversation, read from the messages the Manager stored. Live runs are polled by the page, so a new message arrives as
 * soon as the backend records it; ids are the keys, so nothing renders twice. Filters, the open conversation and the selected agent live in
 * the address, so a refresh or a shared link shows the same view. Unanswered requests say so, and say "interrupted" once the run is no longer live.
 */
export function CommunicationWorkspace({ run, live, agent, onAgent, onOpenTrace, focus, onJump }: Props) {
  const [params, setParams] = useSearchParams()
  const filter = (FILTERS.find((f) => f.key === params.get('chat'))?.key ?? 'all') as Filter
  const taskFilter = params.get('task')
  const convParam = Number(params.get('conv'))
  const messages = useMemo(() => [...(run.messages ?? [])].sort((a, b) => a.id - b.id), [run.messages])
  const conversations = useMemo(() => buildConversations(messages, live), [messages, live])
  const byId = useMemo(() => new Map(messages.map((m) => [m.id, m])), [messages])
  const convOf = useMemo(() => { const map = new Map<number, Conversation>(); conversations.forEach((c) => c.messages.forEach((m) => map.set(m.id, c))); return map }, [conversations])
  const selectedConv = Number.isFinite(convParam) && convParam > 0 ? conversations.find((c) => c.id === convParam) ?? null : null
  const tasks = run.tasks ?? []
  const taskTitle = (id: string) => tasks.find((t) => t.task_id === id)?.title ?? ''

  const setParam = useCallback((changes: Record<string, string | null>) => {
    setParams((current) => { const next = new URLSearchParams(current); Object.entries(changes).forEach(([k, v]) => (v ? next.set(k, v) : next.delete(k))); return next }, { replace: true })
  }, [setParams])

  const matching = useMemo(() => messages.filter((m) => matchesFilter(m, filter) && (!agent || m.sender === agent || m.recipient === agent) && (!taskFilter || m.task_id === taskFilter)), [messages, filter, agent, taskFilter])
  const visible = useMemo(() => (selectedConv ? matching.filter((m) => convOf.get(m.id)?.id === selectedConv.id) : matching), [matching, selectedConv, convOf])
  // the rail keeps listing every conversation that matches the filters, so another can be opened without going back first
  const visibleConvs = useMemo(() => {
    const ids = new Set(matching.map((m) => convOf.get(m.id)?.id))
    return conversations.filter((c) => ids.has(c.id) || selectedConv?.id === c.id)
  }, [conversations, matching, convOf, selectedConv])
  const names = useMemo(() => [...new Set(messages.flatMap((m) => [m.sender, m.recipient]))], [messages])
  const taskIds = useMemo(() => [...new Set(messages.map((m) => m.task_id).filter(Boolean))], [messages])
  const directTotal = messages.filter(isDirectMessage).length

  // ---- keeping the view with the newest message, without fighting someone who scrolled up to read
  const scroller = useRef<HTMLDivElement>(null)
  const pinned = useRef(true)
  const seen = useRef(messages.length)
  const [unread, setUnread] = useState(0)
  const onScroll = () => {
    const el = scroller.current
    if (!el) return
    pinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 48
    if (pinned.current) setUnread(0)
  }
  useEffect(() => {
    const added = messages.length - seen.current
    seen.current = messages.length
    if (added <= 0) return
    const el = scroller.current
    if (!el) return
    if (pinned.current) el.scrollTop = el.scrollHeight
    else setUnread((n) => n + added)
  }, [messages.length])
  const toBottom = () => { const el = scroller.current; if (el) { el.scrollTop = el.scrollHeight; setUnread(0) } }

  // ---- expanding details and jumping between related messages
  const [open, setOpen] = useState<Set<number>>(new Set())
  const toggle = (id: number) => setOpen((current) => { const next = new Set(current); if (next.has(id)) next.delete(id); else next.add(id); return next })
  // A jump (from here, the Trace or the agent details) is a `focus` owned by the page. If the message is hidden by a filter the filters are
  // cleared first; once it is on screen it is scrolled to. The highlight is a CSS animation restarted by the focus's nonce.
  const handled = useRef(0)
  const hidden = (target: AgentMessage) => (filter !== 'all' && !matchesFilter(target, filter)) || Boolean(agent && target.sender !== agent && target.recipient !== agent)
    || Boolean(taskFilter && target.task_id !== taskFilter) || Boolean(selectedConv && convOf.get(target.id)?.id !== selectedConv.id)
  useEffect(() => {
    if (!focus || handled.current === focus.nonce) return
    const target = byId.get(focus.id)
    if (!target) { handled.current = focus.nonce; return }
    if (hidden(target)) { setParam({ chat: null, task: null, conv: null }); if (agent) onAgent(null); return }
    const el = scroller.current?.querySelector(`[data-msg="${focus.id}"]`)
    if (!el) return
    handled.current = focus.nonce
    el.scrollIntoView({ block: 'center', behavior: window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' })
  }) // runs after every render until the target is on screen; `handled` makes it a one-shot per jump

  const waiting = live ? conversations.filter((c) => c.state === 'pending') : []
  const filtersActive = filter !== 'all' || Boolean(agent) || Boolean(taskFilter) || Boolean(selectedConv)
  const reset = () => { setParam({ chat: null, task: null, conv: null }); onAgent(null) }

  return (
    <section className="panel comm" aria-label="Live agent communication" id="communication">
      <div className="panel-head comm-head">
        <span className="label">Agent communication</span>
        <span className="comm-counts faint">{plural(messages.length, 'message')} · {directTotal} direct · {plural(conversations.length, 'conversation')}</span>
        {live ? <span className="comm-live" role="status"><Radio size={13} aria-hidden="true" />{waiting.length ? `Updating live · ${waiting.length} waiting for an answer` : 'Updating live'}</span> : null}
      </div>

      <div className="comm-toolbar">
        <div className="comm-seg" role="group" aria-label="Show messages">
          {FILTERS.map((f) => (
            <button key={f.key} type="button" aria-pressed={filter === f.key} title={f.hint} onClick={() => setParam({ chat: f.key === 'all' ? null : f.key })}>
              {f.label}{f.key === 'direct' ? ` (${directTotal})` : ''}
            </button>
          ))}
        </div>
        <label className="comm-select"><span className="faint">Agent</span>
          <select value={agent ?? ''} onChange={(e) => onAgent(e.target.value || null)} aria-label="Filter by agent">
            <option value="">All agents</option>{names.map((n) => <option key={n} value={n}>{n}</option>)}
          </select></label>
        <label className="comm-select"><span className="faint">Task</span>
          <select value={taskFilter ?? ''} onChange={(e) => setParam({ task: e.target.value || null })} aria-label="Filter by task">
            <option value="">All tasks</option>{taskIds.map((id) => <option key={id} value={id}>{id}{taskTitle(id) ? ` · ${taskTitle(id)}` : ''}</option>)}
          </select></label>
        {filtersActive ? <button type="button" className="btn btn-sm" onClick={reset}>Show everything</button> : null}
      </div>

      {messages.length === 0 ? (
        <EmptyState title="No agent communication recorded">{live ? 'Messages appear here the moment the Manager or an agent sends one.' : 'This run has no stored messages. Runs saved before messages were recorded do not.'}</EmptyState>
      ) : (
        <div className="comm-body">
          <nav className="comm-rail" aria-label="Conversations">
            <button type="button" className="comm-conv" aria-current={!selectedConv} onClick={() => setParam({ conv: null })}>
              <span className="comm-conv-title"><ListTree size={14} aria-hidden="true" /> Everything, in order</span>
              <span className="faint">{plural(matching.length, 'message')}</span>
            </button>
            {visibleConvs.map((c) => (
              <button key={c.id} type="button" className={`comm-conv state-${c.state}`} aria-current={selectedConv?.id === c.id} onClick={() => setParam({ conv: String(c.id) })}>
                <span className="comm-conv-title">{pairLabel(c)}</span>
                <span className="comm-conv-meta">
                  <span className={c.direct ? 'msg-direct' : 'msg-managed'}>{c.direct ? 'Direct' : 'Manager'}</span>
                  <span className={`comm-state comm-state-${c.state}`}>{STATE_LABEL[c.state]}</span>
                  {c.escalated ? <span className="comm-state comm-state-escalated">Escalated</span> : null}
                </span>
                <span className="faint comm-conv-sub">{c.task_id ? `${c.task_id}${taskTitle(c.task_id) ? ` · ${taskTitle(c.task_id)}` : ''} · ` : ''}{plural(c.messages.length, 'message')} · {formatClock(c.first)}</span>
              </button>
            ))}
            {visibleConvs.length === 0 ? <p className="faint comm-none">Nothing matches these filters.</p> : null}
          </nav>

          <div className="comm-main">
            {selectedConv ? (
              <div className="comm-thread-head">
                <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  <AgentTag name={selectedConv.parties[0]} /><ArrowRight size={13} aria-hidden="true" className="faint" /><AgentTag name={selectedConv.parties[1]} />
                  <span className={selectedConv.direct ? 'msg-direct' : 'msg-managed'}>{selectedConv.direct ? 'Direct' : 'Manager'}</span>
                  <span className={`comm-state comm-state-${selectedConv.state}`}>{STATE_LABEL[selectedConv.state]}</span>
                </div>
                <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                  {selectedConv.parent !== null ? <button type="button" className="btn btn-sm" onClick={() => onJump(selectedConv.parent as number)}><CornerDownRight size={13} aria-hidden="true" /> Started during #{selectedConv.parent}</button> : null}
                  {selectedConv.task_id ? <button type="button" className="btn btn-sm" onClick={() => onOpenTrace(selectedConv.task_id)}>Task {selectedConv.task_id} in Trace</button> : null}
                </div>
              </div>
            ) : null}
            <div className="comm-scroll" ref={scroller} onScroll={onScroll} tabIndex={0} role="log" aria-label="Messages" aria-live={live ? 'polite' : 'off'}>
              {visible.length === 0 ? <p className="faint comm-none">Nothing matches these filters.</p> : (
                <ol className="comm-list">
                  {visible.map((m, index) => {
                    const conv = convOf.get(m.id)
                    const previous = visible[index - 1]
                    const newConversation = !selectedConv && conv && (!previous || convOf.get(previous.id)?.id !== conv.id)
                    const Icon = AGENT_ICONS[m.sender]
                    const category = categoryOf(m)
                    const replies = messages.filter((r) => r.parent === m.id)
                    const expanded = open.has(m.id)
                    const parent = m.parent !== null && m.parent !== undefined ? byId.get(m.parent) : undefined
                    return (
                      <Fragment key={m.id}>
                        {newConversation ? (
                          <li className="comm-divider" aria-hidden="false">
                            <button type="button" onClick={() => setParam({ conv: String(conv.id) })} title="Open this conversation on its own">
                              {pairLabel(conv)} · {conv.direct ? 'direct' : 'through the Manager'}{conv.task_id ? ` · ${conv.task_id}` : ''}
                            </button>
                          </li>
                        ) : null}
                        <li className={`comm-msg cat-${category}${isDirectMessage(m) ? ' is-direct' : ''}${focus?.id === m.id ? ' is-flash' : ''}`} data-msg={m.id} data-kind={m.kind}>
                          <span className="comm-avatar" aria-hidden="true">{Icon ? <Icon size={16} /> : <span>{m.sender.slice(0, 1)}</span>}</span>
                          <div className="comm-card" key={focus?.id === m.id ? focus.nonce : 0}>
                            <div className="comm-meta">
                              <button type="button" className="comm-who" onClick={() => onAgent(agent === m.sender ? null : m.sender)} title="Show only this agent">{m.sender}</button>
                              <ArrowRight size={12} aria-hidden="true" className="faint" />
                              <button type="button" className="comm-who" onClick={() => onAgent(agent === m.recipient ? null : m.recipient)} title="Show only this agent">{m.recipient}</button>
                              <span className={`comm-type cat-${category}`}>{KIND_LABEL[m.kind]}</span>
                              <span className={isDirectMessage(m) ? 'msg-direct' : 'msg-managed'} title={isDirectMessage(m) ? 'Sent agent to agent; the Manager did not relay it' : 'Sent to or from the Manager or the person'}>{isDirectMessage(m) ? 'Direct' : 'Manager'}</span>
                              {m.status ? <span className={`msg-status msg-status-${m.status}`}>{m.status}</span> : null}
                              <span className="faint mono comm-time">{formatClock(m.time)}</span>
                            </div>
                            <p className="comm-text">{m.summary}</p>
                            <div className="comm-foot">
                              <button type="button" className="comm-link" aria-expanded={expanded} onClick={() => toggle(m.id)}>{expanded ? <ChevronDown size={13} aria-hidden="true" /> : <ChevronRight size={13} aria-hidden="true" />}Details</button>
                              <span className="faint mono">#{m.id}</span>
                              {parent ? <button type="button" className="comm-link" onClick={() => onJump(parent.id)} title={`This message follows from #${parent.id}`}>↳ replies to #{parent.id}</button> : null}
                              {replies.slice(0, 4).map((r) => <button key={r.id} type="button" className="comm-link" onClick={() => onJump(r.id)} title={`Answered or followed by #${r.id}`}>→ #{r.id}</button>)}
                              {replies.length > 4 ? <span className="faint">+{replies.length - 4} more</span> : null}
                              {m.task_id ? <button type="button" className="comm-link" onClick={() => onOpenTrace(m.task_id)}>Task {m.task_id}</button> : null}
                            </div>
                            {expanded ? (
                              <dl className="kv comm-detail">
                                <dt>Task</dt><dd>{m.task_id ? `${m.task_id}${taskTitle(m.task_id) ? ` · ${taskTitle(m.task_id)}` : ''}` : 'Not tied to a task'}</dd>
                                <dt>Kind</dt><dd className="mono">{m.kind} · {CATEGORY_LABEL[category]}</dd>
                                <dt>Sent</dt><dd className="mono">{m.time}</dd>
                                {m.event !== null && m.event !== undefined ? <><dt>Event</dt><dd className="mono">event {m.event + 1}</dd></> : null}
                                {Object.keys(m.refs ?? {}).length ? <><dt>Reads</dt><dd className="mono">{Object.entries(m.refs).map(([k, v]) => `${k}: ${v.map((x) => `#${x}`).join(', ')}`).join(' · ')}</dd></> : null}
                                <dt>Content</dt><dd>{Object.keys(m.payload).length ? <pre className="faint comm-pre">{JSON.stringify(m.payload, null, 2)}</pre> : <span className="faint">No payload recorded</span>}</dd>
                              </dl>
                            ) : null}
                          </div>
                        </li>
                      </Fragment>
                    )
                  })}
                  {waiting.filter((c) => !selectedConv || c.id === selectedConv.id).map((c) => (
                    <li key={`wait-${c.id}`} className="comm-waiting" aria-label={`${c.parties[1]} has not answered yet`}>
                      <span className="comm-dots" aria-hidden="true"><i /><i /><i /></span> {c.parties[1]} has not answered {c.parties[0]}'s request (#{c.id}) yet
                    </li>
                  ))}
                </ol>
              )}
            </div>
            {unread > 0 ? <button type="button" className="comm-new" onClick={toBottom}><ArrowDown size={13} aria-hidden="true" /> {plural(unread, 'new message')}</button> : null}
          </div>
        </div>
      )}
    </section>
  )
}
