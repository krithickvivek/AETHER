import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useConversation, usePostMessage } from '../../api/hooks'
import type { ConversationItem, RoomName } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { Panel } from '../../components/ui/Page'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { formatClock } from '../../lib/format'
import { AgentTag } from '../shared/agentMeta'
import { KIND_LABEL } from '../shared/conversations'

export const ROOMS: { name: RoomName; hint: string }[] = [
  { name: 'general', hint: 'Everything in this project, in order' },
  { name: 'planning', hint: 'Planner and Architect' },
  { name: 'development', hint: 'Developer' },
  { name: 'review', hint: 'Reviewer, corrections and issues raised' },
  { name: 'testing', hint: 'Tester' },
  { name: 'system', hint: 'Manager notices, safety, approvals and run events' },
]

const KIND: Record<string, string> = { ...KIND_LABEL, user_message: 'You', manager_reply: 'Manager reply', event: 'Event' }
const BLOCKED = new Set(['failed', 'declined', 'skipped', 'refused', 'error', 'blocked'])

function Row({ item }: { item: ConversationItem }) {
  const mine = item.sender === 'User'
  const blocked = BLOCKED.has(item.status)
  return (
    <li className={`room-item${mine ? ' room-mine' : ''}${blocked ? ' room-blocked' : ''}`} data-source={item.source} data-kind={item.kind}>
      <div className="row" style={{ flexWrap: 'wrap', gap: 6 }}>
        {mine ? <span className="tag tag-accent">You</span> : <AgentTag name={item.sender} />}
        {item.recipient && item.source !== 'event' ? <span className="faint">to {item.recipient}</span> : null}
        <span className="tag">{KIND[item.kind] ?? item.kind}</span>
        {item.status ? <span className={`tag${blocked ? ' tag-warn' : ''}`}>{item.status}</span> : null}
        {item.direct ? <span className="tag" title="Sent from one agent to another without the Manager">direct</span> : null}
        <span className="faint">{formatClock(item.time)}</span>
        {item.run_id ? (
          <><Link className="faint" to={`/orchestrator/${item.run_id}`} title="Open this execution">task {item.task_sequence ?? '?'} · run {item.run_id.slice(0, 8)}</Link><Link className="faint" to={`/studio/${item.run_id}`} title="Open this execution in the Studio">studio</Link></>
        ) : <span className="faint">not tied to a task</span>}
        {item.room !== 'general' ? <span className="faint">#{item.room}</span> : null}
      </div>
      <p className="room-text">{item.summary}</p>
      {item.detail ? <p className="faint">{item.detail}</p> : null}
    </li>
  )
}

/**
 * The project's rooms. Everything shown was recorded by the backend: agent messages and events from each task's run, and what you and the
 * Manager said to the project. A room is a filter; an empty room means nothing was recorded there, not that something is loading. Posting sends
 * your message to the Manager, which either answers from the project's records or starts a real task (stopping at Checkpoint A).
 */
export function ProjectRooms({ projectId, live }: { projectId: string; live: boolean }) {
  const [room, setRoom] = useState<RoomName>('general')
  const [events, setEvents] = useState(true)
  const [text, setText] = useState('')
  const [recentlyPosted, setRecentlyPosted] = useState(false)
  const feed = useConversation(projectId, room, events, live || recentlyPosted)
  const post = usePostMessage(projectId)
  const end = useRef<HTMLDivElement | null>(null)
  const count = feed.data?.items.length ?? 0
  useEffect(() => { end.current?.scrollIntoView?.({ block: 'nearest' }) }, [count, room])
  useEffect(() => {
    if (!recentlyPosted) return undefined
    const timer = setTimeout(() => setRecentlyPosted(false), 12_000)
    return () => clearTimeout(timer)
  }, [recentlyPosted])

  const submit = () => {
    const value = text.trim()
    if (!value) return
    post.mutate({ text: value, room }, { onSuccess: () => { setText(''); setRecentlyPosted(true) } })
  }

  return (
    <Panel title="Rooms">
      <div className="stack" style={{ gap: 12 }}>
        <div className="row" role="tablist" aria-label="Rooms" style={{ flexWrap: 'wrap' }}>
          {ROOMS.map((r) => (
            <button key={r.name} type="button" role="tab" aria-selected={room === r.name} title={r.hint} className={`chip${room === r.name ? ' chip-on' : ''}`} onClick={() => setRoom(r.name)}>
              #{r.name}{feed.data ? ` · ${feed.data.rooms[r.name] ?? 0}` : ''}
            </button>
          ))}
          <label className="row faint" style={{ gap: 6, marginLeft: 'auto' }}>
            <input type="checkbox" checked={events} onChange={(e) => setEvents(e.target.checked)} /> show run events
          </label>
        </div>
        {feed.isPending ? <LoadingBlock rows={3} label="Loading the conversation" /> : feed.isError ? <ErrorBanner error={feed.error} onRetry={() => void feed.refetch()} title="The conversation could not be loaded." /> : (
          <>
            {feed.data.unreadable_tasks.length ? <Banner tone="warn" title="Some tasks could not be read.">{feed.data.unreadable_tasks.length} task record(s) are damaged or missing and are not shown.</Banner> : null}
            {feed.data.items.length === 0 ? (
              <EmptyState title={`Nothing recorded in #${room} yet`}>
                {room === 'general' ? 'Say something below, or start a task. Agents only appear here after they have actually run.' : 'No agent has recorded anything here. Rooms only show what really happened.'}
              </EmptyState>
            ) : (
              <ul className="plain-list room-feed" aria-label={`Messages in #${room}`} style={{ maxHeight: 420, overflow: 'auto' }}>
                {feed.data.items.map((item) => <Row key={item.key} item={item} />)}
                <div ref={end} />
              </ul>
            )}
          </>
        )}
        <form className="stack" style={{ gap: 8 }} onSubmit={(event) => { event.preventDefault(); submit() }}>
          <label className="field">
            <span className="label">Message to the Manager in #{room}</span>
            <textarea className="input" rows={2} maxLength={2000} value={text} onChange={(event) => setText(event.target.value)}
              placeholder="Ask for the status, or describe something to do. The Manager starts a real task for requests." />
          </label>
          <div className="row">
            <Button variant="primary" type="submit" loading={post.isPending} disabled={!text.trim()}>Send</Button>
            <span className="faint">Requests are planned and stop at Checkpoint A; nothing is built or changed without your approval.</span>
          </div>
          {post.isError ? <ErrorBanner error={post.error} title="The message was not sent." /> : null}
          {post.isSuccess && post.data.reply.status === 'refused' ? <Banner tone="warn" title="The Manager did not start anything.">{post.data.reply.summary}</Banner> : null}
        </form>
      </div>
    </Panel>
  )
}
