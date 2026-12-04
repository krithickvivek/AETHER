import {
  CheckCheck, FolderTree, GitBranch, History, LayoutDashboard, Menu, PencilRuler, Play, Settings, Workflow, X,
  type LucideIcon,
} from 'lucide-react'
import { useState } from 'react'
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

export function AppShell() {
  const location = useLocation()
  // The mobile menu is "open for" one address, so moving to another page closes it without any effect.
  const [openFor, setOpenFor] = useState<string | null>(null)
  const open = openFor === location.pathname
  const setOpen = (value: boolean | ((current: boolean) => boolean)) => {
    const next = typeof value === 'function' ? value(open) : value
    setOpenFor(next ? location.pathname : null)
  }
  const navigate = useNavigate()
  const health = useHealth()
  const { pending } = useRunGroups()
  const section = location.pathname.split('/')[1] ?? ''

  return (
    <div className={`shell${open ? ' nav-open' : ''}`}>
      <aside className="sidebar" aria-label="Main navigation">
        <NavLink to="/" className="brand" aria-label="AETHER home">
          <span className="brand-mark" aria-hidden="true">
            <Workflow size={15} color="var(--accent-text)" />
          </span>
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
      {open ? <div className="scrim" onClick={() => setOpen(false)} aria-hidden="true" /> : null}

      <div className="main">
        <header className="topbar">
          <Button variant="ghost" size="sm" className="menu-button btn-icon" aria-label={open ? 'Close menu' : 'Open menu'} onClick={() => setOpen((value) => !value)} icon={open ? <X size={16} /> : <Menu size={16} />} />
          <span className="topbar-title">{TITLES[section] ?? 'AETHER'}</span>
          <span className="topbar-spacer" />
          <ConnectionPill />
          <Button variant="primary" size="sm" onClick={() => navigate('/planning')}>New plan</Button>
        </header>
        <main className="page" id="content">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
