import { ArrowLeft, Radio } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { runIsLive, useProject, useRun, useRunTrace } from '../../api/hooks'
import type { Run, TraceStep } from '../../api/types'
import { Button } from '../../components/ui/Button'
import { Banner, EmptyState, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ToneStatus } from '../../components/ui/Status'
import { formatClock, plural } from '../../lib/format'
import { AgentTag } from '../shared/agentMeta'
import { KIND_LABEL } from '../shared/conversations'
import { isEngineeringRun } from '../shared/EngineeringPanel'
import { COL_GAP, NODE_H, NODE_W, STATE_LABEL, STATE_TONE, buildStudio, canvasSize, nodeX, nodeY, type Studio, type StudioEdge, type StudioNode } from './studioModel'

const edgePath = (from: StudioNode, to: StudioNode): string => {
  const x1 = nodeX(from) + NODE_W, y1 = nodeY(from) + NODE_H / 2, x2 = nodeX(to), y2 = nodeY(to) + NODE_H / 2
  const mid = Math.max(x1 + 16, x1 + (x2 - x1) / 2)
  return `M ${x1} ${y1} C ${mid} ${y1}, ${x2 - COL_GAP / 2} ${y2}, ${x2} ${y2}`
}

function Graph({ studio, selected, onSelect }: { studio: Studio; selected: string | null; onSelect: (id: string | null) => void }) {
  const { width, height } = canvasSize(studio.nodes)
  const byId = new Map(studio.nodes.map((n) => [n.id, n]))
  return (
    <div className="studio-canvas" role="group" aria-label="Execution graph" tabIndex={-1}>
      <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Execution graph with ${plural(studio.agentTotal, 'agent')}`}>
        <defs><marker id="studio-arrow" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0,0 L8,4 L0,8 z" className="studio-arrow" /></marker></defs>
        {studio.edges.map((edge: StudioEdge) => {
          const from = byId.get(edge.source), to = byId.get(edge.target)
          if (!from || !to) return null
          const hot = selected === edge.source || selected === edge.target
          return <path key={edge.id} d={edgePath(from, to)} className={`studio-edge studio-edge-${edge.status}${hot ? ' is-hot' : ''}`} markerEnd="url(#studio-arrow)" data-edge={`${edge.source}>${edge.target}`} data-status={edge.status} />
        })}
        {studio.nodes.map((node) => (
          <g key={node.id} transform={`translate(${nodeX(node)} ${nodeY(node)})`} role="button" tabIndex={0} aria-pressed={selected === node.id}
            aria-label={`${node.label}: ${STATE_LABEL[node.state]}${node.attempts ? `, attempt ${node.attempts.current} of ${node.attempts.total}` : ''}`}
            className={`studio-node tone-${STATE_TONE[node.state]}${selected === node.id ? ' is-selected' : ''}${node.kind === 'approval' ? ' studio-approval' : ''}`} data-node={node.id} data-state={node.state}
            onClick={() => onSelect(selected === node.id ? null : node.id)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onSelect(selected === node.id ? null : node.id) } }}>
            <rect width={NODE_W} height={NODE_H} rx={8} className="studio-node-box" />
            <text x={14} y={26} className="studio-node-title">{node.label}</text>
            <text x={14} y={46} className="studio-node-state">{STATE_LABEL[node.state]}{node.attempts ? ` · attempt ${node.attempts.current}/${node.attempts.total}` : ''}</text>
          </g>
        ))}
      </svg>
    </div>
  )
}

function Inspector({ run, studio, node, steps, projectId }: { run: Run; studio: Studio; node: StudioNode | null; steps: TraceStep[]; projectId: string | null }) {
  if (!node) {
    return (
      <div className="stack" style={{ gap: 10 }}>
        <h3>Execution</h3>
        <p className="muted">Select a node in the graph to see its recorded activity.</p>
        <dl className="kv">
          <dt>Agents</dt><dd>{studio.agentTotal}</dd>
          <dt>Completed</dt><dd>{studio.counts.completed} of {studio.agentTotal}</dd>
          <dt>Running</dt><dd>{studio.counts.running}</dd>
          <dt>Failed or blocked</dt><dd>{studio.counts.failed + studio.counts.blocked}</dd>
          <dt>Files</dt><dd>{run.files.length}</dd>
          <dt>Messages</dt><dd>{run.messages.length}</dd>
        </dl>
      </div>
    )
  }
  if (node.kind === 'approval') {
    const approval = run.approvals.find((a) => `approval:${a.checkpoint}` === node.id)
    return (
      <div className="stack" style={{ gap: 10 }}>
        <h3>{node.label}</h3>
        <ToneStatus tone={STATE_TONE[node.state]} label={STATE_LABEL[node.state]} variant="tonal" />
        <p>{node.detail}</p>
        {approval ? <p className="faint">Recorded {formatClock(approval.time)}{approval.choice ? ` · choice: ${approval.choice}` : ''}</p> : null}
        <Link className="btn btn-ghost btn-sm" to={`/approvals/${run.run_id ?? ''}`}>{node.state === 'awaiting_approval' ? 'Decide on the Approvals page' : 'Open the Approvals page'}</Link>
      </div>
    )
  }
  const mine = run.messages.filter((m) => m.sender === node.id || m.recipient === node.id)
  const events = (run.events ?? []).filter((e) => e.agent === node.id)
  const files = run.files.filter((f) => f.author === node.id)
  const mySteps = steps.filter((s) => s.agent === node.id)
  return (
    <div className="stack" style={{ gap: 12 }}>
      <div className="row" style={{ gap: 8 }}><AgentTag name={node.id} /><ToneStatus tone={STATE_TONE[node.state]} label={STATE_LABEL[node.state]} variant="tonal" /></div>
      {node.detail ? <p>{node.detail}</p> : null}
      {node.attempts ? <Banner tone="warn" title={`Retried: attempt ${node.attempts.current} of ${node.attempts.total}`}>The agent failed earlier and was run again; each failed attempt is an event below.</Banner> : null}
      {node.state === 'failed' || node.state === 'blocked' ? <Banner tone="error" title={node.state === 'blocked' ? 'This agent could not start' : 'This agent failed'}>{node.detail || 'See its events below.'}</Banner> : null}
      <dl className="kv">
        {node.task ? (<><dt>Current task</dt><dd>{node.task}</dd></>) : null}
        {node.lastAction ? (<><dt>Last action</dt><dd>{node.lastAction}</dd></>) : null}
        <dt>Waited for</dt><dd>{node.dependsOn.length ? node.dependsOn.join(', ') : 'nothing'}</dd>
      </dl>
      <section aria-label="Assigned tasks">
        <div className="label">Assigned tasks</div>
        {mySteps.length ? <ul className="plain-list">{mySteps.map((s) => (
          <li key={s.task_id}><strong>{s.title}</strong> <span className="tag">{s.status}</span>{s.reason ? <span className="faint"> · {s.reason}</span> : null}<div className="faint">asked {formatClock(s.requested_at)}{s.answered_at ? `, answered ${formatClock(s.answered_at)}` : ', no answer yet'}</div></li>
        ))}</ul> : <p className="muted">No task was assigned to this agent in this execution.</p>}
      </section>
      <section aria-label="Outputs">
        <div className="label">Outputs</div>
        {files.length ? <ul className="plain-list">{files.map((f) => <li key={f.path}><Link to={`/files/${run.run_id ?? ''}?path=${encodeURIComponent(f.path)}`} className="mono">{f.path}</Link></li>)}</ul> : <p className="muted">No files are attributed to this agent.</p>}
      </section>
      <section aria-label="Messages">
        <div className="label">Messages ({mine.length})</div>
        {mine.length ? <ul className="plain-list">{mine.slice(-8).map((m) => <li key={m.id}><span className="tag">{KIND_LABEL[m.kind] ?? m.kind}</span> <span className="faint">{m.sender} → {m.recipient} · {formatClock(m.time)}</span><div>{m.summary}</div></li>)}</ul> : <p className="muted">No messages recorded.</p>}
        {projectId ? <Link className="faint" to={`/projects/${projectId}`}>Open the project's rooms</Link> : null}
        {isEngineeringRun(run) ? <Link className="faint" to={`/orchestrator/${run.run_id ?? ''}#engineering`}>Review the diff, tests and promotion</Link> : null}
      </section>
      <section aria-label="Events">
        <div className="label">Events ({events.length})</div>
        {events.length ? <ul className="plain-list">{events.slice(-8).map((e, i) => <li key={`${e.time}-${i}`}><span className="tag">{e.status}</span> {e.action} <span className="faint">{formatClock(e.time)}</span></li>)}</ul> : <p className="muted">No events recorded.</p>}
      </section>
    </div>
  )
}

/**
 * The Orchestration Studio: one execution as a graph of the agents the Manager planned. Every node, edge, state and number is read from the stored run
 * (plan, agent states, hand-offs, delegations, approvals, events) and is refreshed while the run is live. No percentages and no activity are invented.
 */
export function StudioPage() {
  const { runId } = useParams()
  const run = useRun(runId)
  const live = runIsLive(run.data)
  const trace = useRunTrace(runId, live)
  const projectId = run.data?.project_id ?? null
  const project = useProject(projectId ?? undefined)
  const [selected, setSelected] = useState<string | null>(null)
  const studio = useMemo(() => (run.data ? buildStudio(run.data) : null), [run.data])
  const node = studio?.nodes.find((n) => n.id === selected) ?? null

  return (
    <div className="studio" data-live={live ? 'true' : 'false'}>
      <header className="studio-bar">
        <Link className="btn btn-ghost btn-sm" to={runId ? `/orchestrator/${runId}` : '/orchestrator'}><ArrowLeft size={14} aria-hidden="true" /> Back</Link>
        <h1 className="studio-title">Orchestration Studio</h1>
        {run.data ? <span className="faint studio-req" title={run.data.requirement}>{run.data.task_title ?? run.data.requirement}</span> : null}
        <span className="studio-spacer" />
        {run.data ? <ToneStatus tone={live ? 'active' : run.data.status === 'completed' ? 'done' : run.data.status === 'failed' ? 'fail' : run.data.status === 'awaiting_approval' ? 'wait' : 'idle'} label={run.data.status ?? 'unknown'} variant="icon" /> : null}
        {live ? <span className="status status-icon tone-active"><Radio className="status-glyph" size={15} aria-hidden="true" /><span className="status-label">Live, refreshing every 1.5 s</span></span> : null}
        {run.dataUpdatedAt ? <span className="faint">updated {formatClock(new Date(run.dataUpdatedAt).toISOString())}</span> : null}
        <Button variant="ghost" size="sm" onClick={() => { void run.refetch(); void trace.refetch() }} loading={run.isFetching}>Refresh</Button>
      </header>
      {!runId ? <div className="studio-body"><EmptyState title="Choose an execution">Open the Studio from a project task or the Orchestrator to see its graph.</EmptyState></div> : run.isPending ? <div className="studio-body"><LoadingBlock rows={4} label="Loading the execution" /></div> : run.isError ? (
        <div className="studio-body"><ErrorBanner error={run.error} onRetry={() => void run.refetch()} title="This execution could not be loaded." /></div>
      ) : !studio || studio.nodes.length === 0 ? (
        <div className="studio-body"><EmptyState title="No agents have been planned yet">The Manager has not recorded a plan for this execution, so there is nothing to draw. This page updates once it does.</EmptyState></div>
      ) : (
        <div className="studio-body">
          <aside className="studio-side" aria-label="Executions of this project">
            <div className="label">Executions</div>
            {project.data ? <ul className="plain-list">{project.data.tasks.map((t) => (
              <li key={t.run_id}><Link to={`/studio/${t.run_id}`} aria-current={t.run_id === runId ? 'page' : undefined} className={t.run_id === runId ? 'is-current' : ''}>task {t.sequence ?? '?'} · {t.title}</Link> <span className="tag">{t.status}</span></li>
            ))}</ul> : <p className="muted">{projectId ? 'Loading…' : 'This execution is not part of a project.'}</p>}
            <div className="label">Progress</div>
            <p>{studio.counts.completed} of {plural(studio.agentTotal, 'agent')} completed{studio.counts.running ? `, ${studio.counts.running} running` : ''}{studio.counts.failed + studio.counts.blocked ? `, ${studio.counts.failed + studio.counts.blocked} failed or blocked` : ''}.</p>
            {run.data.developer_error ? <Banner tone="error" title="The Developer failed">{run.data.developer_error}</Banner> : null}
            {run.data.error ? <Banner tone="error" title="Planning failed">{run.data.error}</Banner> : null}
            {studio.awaitingApproval ? <Banner tone="warn" title="Waiting for your approval">Nothing will be built until you decide at Checkpoint A.</Banner> : null}
          </aside>
          <main className="studio-main"><Graph studio={studio} selected={selected} onSelect={setSelected} />
            <ul className="studio-legend plain-list" aria-label="Legend">
              <li><span className="studio-key studio-edge-handed_off" />hand-off recorded</li>
              <li><span className="studio-key studio-edge-waiting" />waiting for the previous agent</li>
              <li><span className="studio-key studio-edge-blocked" />blocked: the previous agent failed or was skipped</li>
              <li><span className="studio-key studio-edge-delegated" />Manager delegation</li>
            </ul>
          </main>
          <aside className="studio-inspector" aria-label="Details"><Inspector run={run.data} studio={studio} node={node} steps={trace.data?.steps ?? []} projectId={projectId} /></aside>
        </div>
      )}
    </div>
  )
}
