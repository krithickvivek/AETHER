import {
  CheckCheck, FolderTree, GitBranch, History, LayoutDashboard, PanelLeftClose, PanelLeftOpen, PencilRuler, Play, Plus, Settings,
  type LucideIcon,
} from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation, useNavigate } from 'react-router-dom'
import { useHealth } from '../api/hooks'
import { BrandLockup } from '../components/brand/BrandMark'
import { Button } from '../components/ui/Button'
import { ThemeToggle } from '../components/ui/ThemeToggle'
import { GlassLoader } from '../components/ui/GlassLoader'
import { mountDotField } from '../lib/dotField'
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
const SIDEBAR_KEY = 'aether-sidebar'

/** The sidebar is open by default. A person can close it to a slim icon rail (and reopen it); the choice is remembered. */
function useSidebarCollapsed(): [boolean, () => void] {
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(SIDEBAR_KEY) === 'closed' } catch { return false }
  })
  const toggle = () => setCollapsed((value) => {
    try { localStorage.setItem(SIDEBAR_KEY, value ? 'open' : 'closed') } catch { /* the choice just is not remembered */ }
    return !value
  })
  return [collapsed, toggle]
}

export function AppShell() {
  const [collapsed, toggleSidebar] = useSidebarCollapsed()
  const location = useLocation()
  const navigate = useNavigate()
  const { pending } = useRunGroups()
  const section = location.pathname.split('/')[1] ?? ''
  // The active pill, hover well and dot beam of the navigation run on their own animation loop (lib/navSpotlight.ts).
  const navRef = useRef<HTMLElement>(null)
  useEffect(() => {
    const nav = navRef.current
    if (!nav || typeof window.matchMedia !== 'function') return undefined
    return mountNavSpotlight(nav, window.matchMedia('(max-width: 980px)'))
  }, [])
  // The dotted ground behind every page reacts slightly to the pointer (lib/dotField.ts).
  const dotsRef = useRef<HTMLCanvasElement>(null)
  useEffect(() => (dotsRef.current ? mountDotField(dotsRef.current) : undefined), [])
  // Each time a page opens, the AETHER loader shows for a moment, however quick the page is.
  const [shown, setShown] = useState<string | null>(null)
  const opening = shown !== section
  useEffect(() => {
    const timer = window.setTimeout(() => setShown(section), 560)
    return () => window.clearTimeout(timer)
  }, [section])
  // On a narrow screen the tabs scroll sideways: keep the current page's tab in view.
  useEffect(() => {
    document.querySelector('.nav-link.active')?.scrollIntoView?.({ inline: 'center', block: 'nearest' })
  }, [section])

  return (
    <div className="shell" data-collapsed={collapsed ? '' : undefined}>
      <canvas className="dot-field" ref={dotsRef} aria-hidden="true" />
      <aside className="sidebar" id="sidebar" aria-label="Main navigation">
        <NavLink to="/" className="brand" aria-label="AETHER home" title="AETHER">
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
                <NavLink key={item.to} to={item.to} end={item.end} title={item.label} className={({ isActive }) => `nav-link${isActive ? ' active' : ''}`}>
                  <item.icon size={16} aria-hidden="true" />
                  <span className="nav-label">{item.label}</span>
                  {item.badge && pending.length > 0 ? (
                    <span className="nav-badge" aria-label={`${pending.length} waiting`}>{pending.length}</span>
                  ) : null}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <canvas className="spot-beam spot-beam-side" data-spot-part="beam-side" aria-hidden="true" />
      </aside>

      <div className="main">
        <header className="topbar">
          <button type="button" className="btn btn-ghost btn-icon btn-sm sidebar-toggle" onClick={toggleSidebar} aria-expanded={!collapsed} aria-controls="sidebar"
            aria-label={collapsed ? 'Open the side panel' : 'Close the side panel'} title={collapsed ? 'Open the side panel' : 'Close the side panel'}>
            {collapsed ? <PanelLeftOpen size={18} aria-hidden="true" /> : <PanelLeftClose size={18} aria-hidden="true" />}
          </button>
          <span className="topbar-title">{TITLES[section] ?? 'AETHER'}</span>
          <span className="topbar-spacer" />
          <ConnectionPill />
          <ThemeToggle />
          <Button variant="primary" size="sm" icon={<Plus size={15} />} onClick={() => navigate('/planning')}>New project</Button>
        </header>
        <main className="page" id="content" key={section}>
          <Outlet />
        </main>
        <div className="route-loader" data-show={opening ? 'true' : 'false'} aria-hidden="true">
          {opening ? <GlassLoader pill="Opening" label={TITLES[section] ?? 'AETHER'} card announce={false} /> : null}
        </div>
      </div>
    </div>
  )
}
