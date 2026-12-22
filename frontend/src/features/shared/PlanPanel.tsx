import { Sparkles } from 'lucide-react'
import type { Run } from '../../api/types'
import { Banner, EmptyState } from '../../components/ui/States'
import { plural } from '../../lib/format'

/** The plan as the API describes it: phases, numbered steps and where each step came from. */
export function PlanPanel({ run }: { run: Run }) {
  const plan = run.plan
  if (!plan) {
    return (
      <EmptyState title="No plan was produced">
        {run.error ?? 'The Manager stopped before the Planner ran.'}
      </EmptyState>
    )
  }
  const steps = new Map(plan.steps.map((step) => [step.number, step]))
  return (
    <div>
      {plan.ai_generated || run.fallback_reason ? (
        <div className="stack" style={{ padding: '16px 20px 4px', margin: '0 -20px' }}>
          {plan.ai_generated ? (
            <Banner tone="warn" title="AI-written plan.">
              A small local model wrote these steps. They passed the automatic checks but can still be incomplete or wrong, so review them.
            </Banner>
          ) : null}
          {run.fallback_reason ? (
            <Banner tone="info" title="Fallback used.">
              {run.fallback_reason}
            </Banner>
          ) : null}
        </div>
      ) : null}
      {plan.phases.map((phase) => (
        <section className="phase" key={phase.name} aria-label={phase.name}>
          <div className="phase-name">
            <h3>{phase.name}</h3>
            <span className="faint">{plural(phase.step_numbers.length, 'step')}</span>
          </div>
          {phase.step_numbers.map((number) => {
            const step = steps.get(number)
            if (!step) return null
            return (
              <div className="step" key={number}>
                <span className="step-no">{String(number).padStart(2, '0')}</span>
                <span>{step.description}</span>
                {step.origin ? (
                  <span className={`tag${step.origin.toLowerCase().includes('local ai') ? ' tag-accent' : ''}`}>
                    {step.origin.toLowerCase().includes('local ai') ? <Sparkles size={11} style={{ marginRight: 4 }} /> : null}
                    {step.origin}
                  </span>
                ) : <span />}
              </div>
            )
          })}
        </section>
      ))}
    </div>
  )
}

export function Features({ run }: { run: Run }) {
  const features = run.brief?.features ?? []
  if (features.length === 0) return <span className="faint">Core steps only (no extra feature detected)</span>
  return (
    <div className="features">
      {features.map((feature) => <span className="tag tag-accent" key={feature.key}>{feature.label}</span>)}
    </div>
  )
}
