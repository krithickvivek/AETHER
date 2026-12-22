/** Presentation helpers only. No business rules: eligibility, fit and progress always come from the API. */

/** Presentation tones. Each maps to one semantic colour family (--status-*): done=success, wait=warning, fail=error,
 *  info=information, active=running, idle=neutral. Unknown statuses fall back to idle (neutral grey, never a colour). */
export type Tone = 'done' | 'active' | 'wait' | 'fail' | 'info' | 'idle'

const TONES: Record<string, Tone> = {
  // run status
  completed: 'done', running: 'active', awaiting_approval: 'wait', failed: 'fail', cancelled: 'idle',
  // job state
  succeeded: 'done', queued: 'wait', interrupted: 'fail',
  // event and progress step status
  done: 'done', current: 'active', waiting: 'wait', skipped: 'idle', pending: 'idle',
  // other
  // approval decisions
  approved: 'done', rejected: 'fail', expired: 'idle', info: 'info',
  ok: 'done', warn: 'wait', neutral: 'idle', fail: 'fail',
}

const LABELS: Record<string, string> = {
  awaiting_approval: 'Awaiting approval',
  approved: 'Approved',
  rejected: 'Rejected',
  expired: 'Expired',
}

export const toneOf = (status: string | null | undefined): Tone => (status ? (TONES[status] ?? 'idle') : 'idle')

export function labelOf(status: string | null | undefined): string {
  if (!status) return 'Unknown'
  const known = LABELS[status]
  if (known) return known
  const text = status.replace(/_/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

/** The core's timestamps are naive local ISO strings ("2026-11-26T14:03:09"). */
export function parseTime(value: string | null | undefined): Date | null {
  if (!value) return null
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? null : date
}

export function formatDateTime(value: string | null | undefined): string {
  const date = parseTime(value)
  if (!date) return value ?? '—'
  return date.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
}

export function formatClock(value: string | null | undefined): string {
  const date = parseTime(value)
  return date ? date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' }) : (value ?? '—')
}

export function formatRelative(value: string | null | undefined, now: Date = new Date()): string {
  const date = parseTime(value)
  if (!date) return value ?? '—'
  const seconds = Math.round((now.getTime() - date.getTime()) / 1000)
  if (seconds < 45) return 'just now'
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`
  if (seconds < 86_400) return `${Math.round(seconds / 3600)} h ago`
  if (seconds < 7 * 86_400) return `${Math.round(seconds / 86_400)} d ago`
  return formatDateTime(value)
}

export function formatDuration(milliseconds: number | null | undefined): string {
  if (milliseconds === null || milliseconds === undefined) return '—'
  if (milliseconds < 1000) return `${Math.round(milliseconds)} ms`
  const seconds = milliseconds / 1000
  if (seconds < 60) return `${seconds.toFixed(1)} s`
  return `${Math.floor(seconds / 60)} min ${Math.round(seconds % 60)} s`
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} kB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

export const shortId = (value: string | null | undefined, length = 8): string => (value ? value.slice(0, length) : '—')

export function truncate(text: string, length: number): string {
  const clean = text.replace(/\s+/g, ' ').trim()
  return clean.length > length ? `${clean.slice(0, length - 1)}…` : clean
}

export const plural = (count: number, one: string, many = `${one}s`): string => `${count} ${count === 1 ? one : many}`

/** Group file paths into a folder tree for display. */
export interface TreeNode {
  name: string
  path: string
  children: TreeNode[]
  isFile: boolean
}

export function buildTree(paths: string[]): TreeNode[] {
  const root: TreeNode = { name: '', path: '', children: [], isFile: false }
  for (const path of [...paths].sort()) {
    let node = root
    const parts = path.split('/')
    parts.forEach((part, index) => {
      const full = parts.slice(0, index + 1).join('/')
      let child = node.children.find((item) => item.name === part)
      if (!child) {
        child = { name: part, path: full, children: [], isFile: index === parts.length - 1 }
        node.children.push(child)
      }
      node = child
    })
  }
  const order = (nodes: TreeNode[]): TreeNode[] =>
    nodes
      .map((node) => ({ ...node, children: order(node.children) }))
      .sort((a, b) => Number(a.isFile) - Number(b.isFile) || a.name.localeCompare(b.name))
  return order(root.children)
}
