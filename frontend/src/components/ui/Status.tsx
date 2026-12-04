import { labelOf, toneOf } from '../../lib/format'
import type { ProgressStep } from '../../api/types'

/** A status as the backend reports it, shown with a colour and a plain label. */
export function StatusChip({ status, label }: { status: string | null | undefined; label?: string }) {
  const tone = toneOf(status)
  return (
    <span className={`chip tone-${tone}`}>
      <span className="dot" aria-hidden="true" />
      {label ?? labelOf(status)}
    </span>
  )
}

/** The four-step strip (Requirement, Plan, Approval, Generated files) exactly as the API computed it. */
export function ProgressStrip({ steps }: { steps: ProgressStep[] }) {
  return (
    <ol className="progress" style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="Run progress">
      {steps.map((step) => (
        <li key={step.title} className={`progress-step tone-${toneOf(step.status)}`}>
          <div className="progress-bar" />
          <div className="progress-title">{step.title}</div>
          <div className="progress-detail">{step.detail || labelOf(step.status)}</div>
        </li>
      ))}
    </ol>
  )
}
