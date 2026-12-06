import {
  CheckCheck, FolderTree, GitBranch, History, LayoutDashboard, PencilRuler, Play, Settings,
  type LucideIcon,
} from 'lucide-react'
import { useEffect } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useHealth } from '../api/hooks'
import { Button } from '../components/ui/Button'
import { shortId } from '../lib/format'
import { useRunGroups } from './derived'

interface NavItem { to: string; label: string; icon: LucideIcon; end?: boolean; badge?: boolean }

const NAV: { group: string; items: NavItem[] }[] = [
  { group: 'Overview', items: [
    { to: '/', label: 'Dashboard', icon: LayoutDashboard, end: true },
    { to: '/orchestrator', label: 'Orchestrator', icon: GitBranch },
  ] },
  { group: 'Workflow', items: [
    { to: '/planning', label: 'Planning', icon: PencilRuler },
    { to: '/approvals', label: 'Approvals', icon: CheckCheck, badge: true },
    { to: '/execution', label: 'Execution', icon: Play },
  ] },
  { group: 'Project', items: [
    { to: '/files', label: 'Files', icon: FolderTree },
    { to: '/history', label: 'History', icon: History },
  ] },
  { group: 'System', items: [{ to: '/settings', label: 'Settings', icon: Settings }] },
]

const TITLES: Record<string, string> = {
  '': 'Dashboard', orchestrator: 'Orchestrator', planning: 'Planning', approvals: 'Approvals', execution: 'Execution',
  files: 'Files', history: 'History', settings: 'Settings',
}

export function ConnectionPill() {
  const health = useHealth()
  if (health.isPending) return <span className="pill"><span className="spinner" /> Connecting</span>
  if (health.isError) {
    return (
      <span className="pill tone-fail" title="The AETHER API did not answer. Start it with: python -m aether_api --dev">
        <span className="dot" style={{ background: 'var(--fail)' }} /> API offline
      </span>
    )
  }
  const data = health.data
  return (
    <span className="pill" title={`API ${data.api_version} · instance ${data.instance_id}`}>
      <span className="dot" style={{ background: data.writes_enabled ? 'var(--done)' : 'var(--wait)' }} />
      {data.writes_enabled ? 'API connected' : 'API read-only'}
    </span>
  )
}

/** The AETHER mark: a drawn "A" with a single point above it. Plain strokes, no fill, no effects. */
function Mark() {
  return (
    <svg width="28" height="28" viewBox="0 0 28 28" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M6 23 14 6l8 17" />
      <path d="M9.6 17h8.8" />
      <circle cx="14" cy="2.6" r="0.9" fill="currentColor" stroke="none" />
    </svg>
  )
}

/**
 * The shell has no collapsible menu. On a wide screen the sidebar is always there; on a narrow one the same links become
 * a row of tabs under the brand. Either way every page is one click away and there is no open/closed state to get wrong.
 */
export function AppShell() {
  const location = useLocation()
  const navigate = useNavigate()
  const health = useHealth()
  const { pending } = useRunGroups()
  const section = location.pathname.split('/')[1] ?? ''
  // On a narrow screen the tabs scroll sideways: keep the current page's tab in view.
  useEffect(() => {
    document.querySelector('.nav-link.active')?.scrollIntoView?.({ inline: 'center', block: 'nearest' })
  }, [section])

  return (
    <div className="shell">
      <aside className="sidebar" aria-label="Main navigation">
        <NavLink to="/" className="brand" aria-label="AETHER home">
          <span className="brand-mark" aria-hidden="true"><Mark /></span>
          <span>
            <div className="brand-name">AETHER</div>
            <div className="brand-sub">Engineering workspace</div>
          </span>
        </NavLink>
        <nav className="nav">
          {NAV.map((group) => (
            <div key={group.group} style={{ display: 'contents' }}>
              <div className="nav-group">{group.group}</div>
              {group.items.map((item) => (
                <NavLink key={item.to} to={item.to} end={item.end} className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
                  <item.icon size={16} aria-hidden="true" />
                  {item.label}
                  {item.badge && pending.length > 0 ? (
                    <span className="nav-badge" aria-label={`${pending.length} waiting`}>{pending.length}</span>
                  ) : null}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="sidebar-foot">
          {health.data ? (
            <>
              <span>API {health.data.api_version} · {shortId(health.data.instance_id, 6)}</span>
              <span>{health.data.writes_enabled ? 'Writes enabled' : 'Read-only mode'}</span>
            </>
          ) : (
            <span>{health.isError ? 'API not reachable' : 'Connecting…'}</span>
          )}
          <a href="http://localhost:8501" target="_blank" rel="noreferrer" className="faint">Classic interface (Streamlit)</a>
        </div>
      </aside>

      <div className="main">
        <header className="topbar">
          <span className="topbar-title">{TITLES[section] ?? 'AETHER'}</span>
          <span className="topbar-spacer" />
          <ConnectionPill />
          <Button variant="primary" size="sm" onClick={() => navigate('/planning')}>New plan</Button>
        </header>
        <main className="page" id="content" key={section}>
          <Outlet />
        </main>
      </div>
    </div>
  )
}
