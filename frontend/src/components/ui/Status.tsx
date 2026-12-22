import { Circle, CircleAlert, CircleCheck, CircleX, Clock, Info, LoaderCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import type { ProgressStep } from '../../api/types'
import { labelOf, toneOf, type Tone } from '../../lib/format'

/**
 * One status system, several presentations. The meaning (tone) always comes from lib/format.ts and the colours from the
 * --status-* tokens, so every presentation agrees; only the form changes with the page:
 *   dot       Dashboard, Files, Execution, Settings: small indicator dot + text, no pill
 *   icon      Orchestrator: icon + text
 *   tonal     Planning: soft tinted label with a border
 *   decision  Approvals: larger tinted label with icon, for states that need the person's attention
 *   text      History: quiet text with a small indicator
 * Colour is never the only signal: every presentation carries the status word, and icons are decorative (aria-hidden).
 */
export type StatusVariant = 'dot' | 'icon' | 'tonal' | 'decision' | 'text'

const ICONS: Record<Tone, typeof Circle> = { done: CircleCheck, active: LoaderCircle, wait: Clock, fail: CircleAlert, info: Info, idle: Circle }
/** Rejected is a refusal rather than a fault, so the decision presentation shows a cross instead of an alert. */
const DECISION_ICON: Record<string, typeof Circle> = { rejected: CircleX, cancelled: CircleX }

interface BaseProps { label: string; variant?: StatusVariant; className?: string }

/** Presentation of an already-resolved tone. Use `StatusChip` when you have the backend's status string. */
export function ToneStatus({ tone, label, variant = 'dot', className = '', iconKey }: BaseProps & { tone: Tone; iconKey?: string }) {
  const Icon = (iconKey && DECISION_ICON[iconKey]) || ICONS[tone]
  const mark: ReactNode = variant === 'icon' || variant === 'decision'
    ? <Icon className={`status-glyph${tone === 'active' ? ' is-spinning' : ''}`} size={variant === 'decision' ? 16 : 15} strokeWidth={1.9} aria-hidden="true" />
    : <span className="dot" aria-hidden="true" />
  return (
    <span className={`status status-${variant} tone-${tone} ${className}`.trim()} data-tone={tone}>
      {mark}
      <span className="status-label">{label}</span>
    </span>
  )
}

/** A status as the backend reports it. Unknown or missing values render as a neutral grey "Unknown"/label, never as an error. */
export function StatusChip({ status, label, variant = 'dot' }: { status: string | null | undefined; label?: string; variant?: StatusVariant }) {
  return <ToneStatus tone={toneOf(status)} label={label ?? (variant === 'decision' && status === 'awaiting_approval' ? 'Awaiting your decision' : labelOf(status))} variant={variant} iconKey={status ?? undefined} />
}

/** The four-step strip (Requirement, Plan, Approval, Generated files) exactly as the API computed it. */
export function ProgressStrip({ steps }: { steps: ProgressStep[] }) {
  return (
    <ol className="progress" style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="Run progress">
      {steps.map((step) => (
        <li key={step.title} className={`progress-step tone-${toneOf(step.status)}`}>
          <div className="progress-bar" role="presentation" />
          <div className="progress-title">{step.title}</div>
          <div className="progress-detail">{step.detail || labelOf(step.status)}</div>
        </li>
      ))}
    </ol>
  )
}
