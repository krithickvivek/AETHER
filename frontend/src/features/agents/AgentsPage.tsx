import { Bot } from 'lucide-react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { useAgents } from '../../api/hooks'
import type { AgentInfo, AgentsDirectory } from '../../api/types'
import { PageHead, Panel } from '../../components/ui/Page'
import { Banner, ErrorBanner, LoadingBlock } from '../../components/ui/States'
import { ToneStatus } from '../../components/ui/Status'
import { formatRelative } from '../../lib/format'
import { AGENT_ICONS, availabilityView, nodeView } from '../shared/agentMeta'
import { ReviewPanel, TestPanel } from '../shared/VerificationPanel'

function Roster({ agents, selected, onSelect }: { agents: AgentInfo[]; selected: string; onSelect: (name: string) => void }) {
  const domains = [...new Set(agents.map((agent) => agent.domain))]
  return (
    <div className="stack" style={{ gap: 20 }}>
      {domains.map((domain) => {
        const members = agents.filter((agent) => agent.domain === domain)
        const built = members.filter((agent) => agent.maturity === 'implemented').length
        return (
          <section key={domain} aria-label={`${domain} agents`} className="stack" style={{ gap: 8 }}>
            <div className="spread"><h3 className="agent-domain">{domain === 'software' ? 'Software engineering' : 'Machine learning engineering'}</h3><span className="faint">{built} of {members.length} built</span></div>
            <ul className="agent-list" style={{ listStyle: 'none', margin: 0, padding: 0 }}>
              {members.map((agent) => {
                const Icon = AGENT_ICONS[agent.name] ?? Bot
                const view = availabilityView(agent.availability)
                const inRun = agent.in_selected_run ? nodeView(agent.in_selected_run, agent.availability) : null
                return (
                  <li key={agent.name}>
                    <button type="button" className={`agent-card${selected === agent.name ? ' is-selected' : ''}${agent.maturity === 'planned' ? ' is-planned' : ''}`} aria-pressed={selected === agent.name} onClick={() => onSelect(agent.name)}>
                      <span className="agent-icon" aria-hidden="true"><Icon size={18} /></span>
                      <span className="agent-main"><span className="agent-name">{agent.name}</span><span className="agent-role">{agent.role}</span></span>
                      <span className="agent-badges"><ToneStatus tone={view.tone} label={agent.maturity === 'planned' ? 'Roadmap' : view.label} />{inRun ? <span className={`tag${inRun.key === 'none' || inRun.key === 'off' ? '' : ' tag-accent'}`}>{inRun.key === 'none' || inRun.key === 'off' ? 'Not in run' : `In run: ${inRun.label}`}</span> : null}</span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </section>
        )
      })}
    </div>
  )
}

const List = ({ items, empty }: { items: string[]; empty: string }) => (items.length ? <ul className="agent-points">{items.map((item) => <li key={item}>{item}</li>)}</ul> : <span className="faint">{empty}</span>)

function Detail({ agent, data }: { agent: AgentInfo; data: AgentsDirectory }) {
  const view = availabilityView(agent.availability)
  const inRun = agent.in_selected_run ? nodeView(agent.in_selected_run, agent.availability) : null
  const Icon = AGENT_ICONS[agent.name] ?? Bot
  if (agent.maturity === 'planned') {
    return (
      <Panel title={agent.name}>
        <div className="stack">
          <Banner tone="info" title="On the roadmap. Nothing is built yet.">{agent.role} This agent has no code, no inputs and no outputs yet, so it cannot be run or shown as working.</Banner>
        </div>
      </Panel>
    )
  }
  return (
    <div className="stack">
      <Panel title={agent.name} actions={<ToneStatus tone={view.tone} label={view.label} variant="tonal" />}>
        <div className="stack" style={{ gap: 14 }}>
          <div className="row" style={{ gap: 12 }}><span className="agent-icon" aria-hidden="true"><Icon size={20} /></span><p className="agent-lead">{agent.role}</p></div>
          <p className="muted">{agent.availability_reason}</p>
          <dl className="kv">
            <dt>Responsibilities</dt><dd><List items={agent.responsibilities} empty="None recorded" /></dd>
            <dt>Receives</dt><dd><List items={agent.inputs} empty="Nothing" /></dd>
            <dt>Produces</dt><dd><List items={agent.outputs} empty="Nothing" /></dd>
            <dt>Depends on</dt><dd>{agent.depends_on.length ? agent.depends_on.join(', ') : 'No other agent'}</dd>
            <dt>Turned on by</dt><dd className="mono">{agent.enabled_by}</dd>
            {data.selected_run ? <><dt>In the selected run</dt><dd>{agent.in_selected_run?.in_run ? `${inRun?.label ?? ''}${agent.in_selected_run.detail ? `: ${agent.in_selected_run.detail}` : ''}` : 'Not involved'} <Link to={`/orchestrator/${data.selected_run}`}>Open the run</Link></dd></> : null}
            <dt>Latest activity</dt><dd>{agent.latest_activity ? <>{agent.latest_activity.action}: {agent.latest_activity.status}{agent.latest_activity.detail ? ` (${agent.latest_activity.detail})` : ''} · {formatRelative(agent.latest_activity.time)} · <Link to={`/execution/${agent.latest_activity.run_id}`}>run {agent.latest_activity.run_id}</Link></> : <span className="faint">No saved run has used this agent yet</span>}</dd>
          </dl>
        </div>
      </Panel>
      {agent.name === 'Reviewer' ? (
        <Panel title="Latest findings" actions={data.latest_review_run ? <Link className="btn btn-sm" to={`/execution/${data.latest_review_run}`}>Open the run</Link> : undefined}>
          {data.latest_review ? <ReviewPanel review={data.latest_review} /> : <p className="muted">No review has been recorded yet. Turn verification on (AETHER_VERIFICATION) and build a project.</p>}
        </Panel>
      ) : null}
      {agent.name === 'Tester' ? (
        <>
          <Panel title="Sandbox">
            <dl className="kv">
              <dt>Engine</dt><dd className="mono">{data.sandbox.engine}</dd>
              <dt>Image</dt><dd className="mono">{data.sandbox.image ?? 'Not set'}</dd>
              <dt>Ready</dt><dd>{data.sandbox.usable ? 'Yes: isolation was proven on this computer' : 'No'}</dd>
              <dt>Why</dt><dd>{data.sandbox.reason}</dd>
            </dl>
            {!data.sandbox.usable ? <p className="faint" style={{ marginTop: 12 }}>Without a usable sandbox the Tester runs nothing. It never runs generated code on this computer.</p> : null}
          </Panel>
          <Panel title="Latest test report" actions={data.latest_tests_run ? <Link className="btn btn-sm" to={`/execution/${data.latest_tests_run}`}>Open the run</Link> : undefined}>
            {data.latest_tests ? <TestPanel report={data.latest_tests} /> : <p className="muted">No test report has been recorded yet.</p>}
          </Panel>
        </>
      ) : null}
    </div>
  )
}

export function AgentsPage() {
  const { name } = useParams()
  const navigate = useNavigate()
  const [search] = useSearchParams()
  const runParam = search.get('run')
  const query = useAgents(runParam)
  const agents = query.data?.agents ?? []
  const selected = agents.find((agent) => agent.name === name) ?? agents[0]
  return (
    <div className="stack" style={{ gap: 28 }}>
      <PageHead title="Agents" subtitle="The engineering team: what each agent is responsible for, what it receives and produces, and whether it can run on this computer right now. Roadmap agents are listed but nothing in them is built." />
      {query.isError ? <ErrorBanner error={query.error} onRetry={() => void query.refetch()} /> : null}
      {query.isPending ? <Panel><LoadingBlock rows={6} /></Panel> : query.data && selected ? (
        <div className="agents-layout">
          <Roster agents={agents} selected={selected.name} onSelect={(next) => navigate(`/agents/${encodeURIComponent(next)}${runParam ? `?run=${encodeURIComponent(runParam)}` : ''}`)} />
          <Detail key={selected.name} agent={selected} data={query.data} />
        </div>
      ) : null}
    </div>
  )
}
