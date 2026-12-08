import {
  CheckCheck, FolderTree, GitBranch, History, LayoutDashboard, PencilRuler, Play, Plus, Settings,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useHealth } from '../api/hooks'
import { BrandLockup } from '../components/brand/BrandMark'
import { Button } from '../components/ui/Button'
import { ThemeToggle } from '../components/ui/ThemeToggle'
import { shortId } from '../lib/format'
import { mountNavSpotlight } from '../lib/navSpotlight'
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
      <span className="pill tone-fail" role="status" title="Unable to connect to the AETHER API. Start it with .\scripts\dev.ps1 or python -m aether_api --dev">
        <span className="dot" /> API unreachable
      </span>
    )
  }
  const data = health.data
  return (
    <span className={`pill ${data.writes_enabled ? 'tone-done' : 'tone-wait'}`} title={`API ${data.api_version} · instance ${data.instance_id}`}>
      <span className="dot" />
      {data.writes_enabled ? 'API connected' : 'API read-only'}
    </span>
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
  // The active pill, hover well and dot beam of the navigation run on their own animation loop (lib/navSpotlight.ts).
  const navRef = useRef<HTMLElement>(null)
  useEffect(() => {
    const nav = navRef.current
    if (!nav || typeof window.matchMedia !== 'function') return undefined
    return mountNavSpotlight(nav, window.matchMedia('(max-width: 980px)'))
  }, [])
  // On a narrow screen the tabs scroll sideways: keep the current page's tab in view.
  useEffect(() => {
    document.querySelector('.nav-link.active')?.scrollIntoView?.({ inline: 'center', block: 'nearest' })
  }, [section])

  return (
    <div className="shell">
      <aside className="sidebar" aria-label="Main navigation">
        <NavLink to="/" className="brand" aria-label="AETHER home">
          <BrandLockup />
        </NavLink>
        <nav className="nav" ref={navRef}>
          <span className="spot-pill" data-spot-part="pill" aria-hidden="true" />
          <span className="spot-well" data-spot-part="well" aria-hidden="true" />
          <canvas className="spot-beam" data-spot-part="beam" aria-hidden="true" />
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
          <ThemeToggle />
          <Button variant="primary" size="sm" icon={<Plus size={15} />} onClick={() => navigate('/planning')}>New project</Button>
        </header>
        <main className="page" id="content" key={section}>
          <Outlet />
        </main>
      </div>
    </div>
  )
}
